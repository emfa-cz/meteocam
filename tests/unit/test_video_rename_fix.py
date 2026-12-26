"""Regression tests for renaming a built timelapse (PATCH /api/videos/{id}).

Renaming is metadata-only and never touches the filesystem: earlier versions
moved the (multi-hundred-MB) video folder/files inside the HTTP request, which
could block the whole server on network/Docker bind mounts and leave the
database pointing at a missing or partial copy, making the timelapse
unplayable.

These tests pin the guarantees:

* a rename only updates the display name in the DB in one short transaction;
  every file/folder keeps its name and path, and no recovery scan runs;
* stale DB paths left by older partial renames are repaired lazily on
  playback/download/check/thumbnail requests and at startup repair, read-only,
  covering old/new/alternate folders, partial vs complete duplicates, and
  legacy layouts, without ever moving or deleting files or stealing a sibling
  video's file/thumbnail;
* invalid/over-long names still return clear 400s and missing videos 404.
"""
import asyncio
import os
import shutil

import pytest
from fastapi import HTTPException

from backend.database import get_db
from backend.routers.videos import (
    VideoRenameRequest,
    check_video_file,
    download_video,
    get_video_thumbnail,
    rename_video,
)
from backend.services.video_path_repair import repair_all_video_paths

from conftest import insert_job


def _insert_video(conn, job_id, name, file_path, thumbnail_path=None,
                  file_size=123, status="completed"):
    conn.execute(
        """
        INSERT INTO processed_videos (
            job_id, job_name, name, file_path, file_size, resolution, framerate,
            quality, total_frames, duration_seconds, status, created_at, thumbnail_path
        ) VALUES (?, 'Test Job', ?, ?, ?, '1920x1080', 30, 'high', 100, 10,
                  ?, '2026-01-01T00:00:00+00:00', ?)
        """,
        (job_id, name, file_path, file_size, status, thumbnail_path),
    )
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def _seed_video_row(file_path, thumbnail_path=None, file_size=123):
    """Seed a job + completed video row without writing any files."""
    with get_db() as conn:
        job_id = insert_job(conn, name="Test Job", capture_path="1_Test Job")
        return _insert_video(
            conn, job_id, "OldName", file_path, thumbnail_path,
            file_size=file_size,
        )


def _write_file(path, content=b"video"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(content)
    return len(content)


def _write_video_files(videos_base, file_path, thumb_path=None,
                       content=b"video", thumb_content=b"thumb"):
    _write_file(os.path.join(videos_base, file_path), content)
    if thumb_path:
        _write_file(os.path.join(videos_base, thumb_path), thumb_content)


def _make_video(videos_base, file_path, thumb_path=None,
                content=b"video", thumb_content=b"thumb"):
    size = len(content)
    video_id = _seed_video_row(file_path, thumb_path, file_size=size)
    _write_video_files(
        videos_base, file_path, thumb_path, content=content,
        thumb_content=thumb_content,
    )
    return video_id


def _db_row(video_id):
    with get_db() as conn:
        return dict(conn.execute(
            "SELECT name, file_path, thumbnail_path FROM processed_videos WHERE id = ?",
            (video_id,),
        ).fetchone())


def test_rename_is_display_only_and_never_touches_files(isolated_db, videos_base, monkeypatch):
    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )

    # Rename must not invoke any filesystem mutation primitive.
    def _forbidden(*args, **kwargs):
        raise AssertionError("rename touched the filesystem")

    monkeypatch.setattr(os, "rename", _forbidden)
    monkeypatch.setattr(shutil, "move", _forbidden)

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))

    assert result["name"] == "New Name"
    assert result["file_path"] == "1_Test Job/1_OldName/OldName.mp4"
    assert result["thumbnail_path"] == "1_Test Job/1_OldName/OldName_thumb.jpg"
    row = _db_row(video_id)
    assert row["name"] == "New Name"
    assert row["file_path"] == "1_Test Job/1_OldName/OldName.mp4"
    assert row["thumbnail_path"] == "1_Test Job/1_OldName/OldName_thumb.jpg"
    assert os.path.isfile(os.path.join(videos_base, "1_Test Job/1_OldName/OldName.mp4"))
    assert os.path.isfile(os.path.join(videos_base, "1_Test Job/1_OldName/OldName_thumb.jpg"))
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job/1_New Name"))

    # Playback/download still points at the untouched file.
    download = asyncio.run(download_video(video_id))
    assert os.path.isfile(download.path)


def test_rename_never_runs_path_recovery_scan(isolated_db, videos_base, monkeypatch):
    """Rename must stay a pure DB update even if disk helpers would fail."""
    from backend.routers import videos as videos_router

    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
    )

    def _boom(*args, **kwargs):
        raise AssertionError("rename performed filesystem work")

    monkeypatch.setattr(videos_router, "is_intact_video_file", _boom)
    monkeypatch.setattr(videos_router, "recover_and_persist_video_paths", _boom)

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="Still Works")))

    assert result["name"] == "Still Works"
    assert _db_row(video_id)["name"] == "Still Works"


def test_rename_saves_even_when_video_file_is_stale_and_download_then_recovers(
    isolated_db, videos_base,
):
    """A broken row from an old partial rename renames instantly; playback heals."""
    video_id = _seed_video_row(
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
        file_size=len(b"video"),
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_New Name/New Name.mp4"),
        b"video",
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_New Name/New Name_thumb.jpg"),
        b"thumb",
    )

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))
    assert result["name"] == "New Name"
    # Rename itself does not touch or scan disk; stale path stays until needed.
    assert result["file_path"] == "1_Test Job/1_OldName/OldName.mp4"

    download = asyncio.run(download_video(video_id))
    expected_video = os.path.join("1_Test Job", "1_New Name", "New Name.mp4")
    expected_thumb = os.path.join("1_Test Job", "1_New Name", "New Name_thumb.jpg")
    assert os.path.isfile(download.path)
    assert os.path.normpath(download.path) == os.path.normpath(
        os.path.join(videos_base, expected_video)
    )
    row = _db_row(video_id)
    assert row["name"] == "New Name"
    assert row["file_path"] == expected_video
    assert row["thumbnail_path"] == expected_thumb


def test_download_recovers_folder_moved_but_files_kept_old_names(isolated_db, videos_base):
    video_id = _seed_video_row(
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
        file_size=len(b"video"),
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_New Name/OldName.mp4"),
        b"video",
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_New Name/OldName_thumb.jpg"),
        b"thumb",
    )

    download = asyncio.run(download_video(video_id))

    expected_video = os.path.join("1_Test Job", "1_New Name", "OldName.mp4")
    expected_thumb = os.path.join("1_Test Job", "1_New Name", "OldName_thumb.jpg")
    assert os.path.isfile(download.path)
    row = _db_row(video_id)
    assert row["file_path"] == expected_video
    assert row["thumbnail_path"] == expected_thumb


def test_download_prefers_complete_copy_over_partial_leftover(isolated_db, videos_base):
    """Pick the file matching the recorded size, not a truncated old copy."""
    video_id = _seed_video_row(
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
        file_size=100,
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_OldName/OldName.mp4"),
        b"x" * 10,  # partial copy left by an interrupted cross-device move
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_New Name/New Name.mp4"),
        b"v" * 100,
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_New Name/New Name_thumb.jpg"),
        b"thumb",
    )

    download = asyncio.run(download_video(video_id))

    expected_video = os.path.join("1_Test Job", "1_New Name", "New Name.mp4")
    assert _db_row(video_id)["file_path"] == expected_video
    assert _db_row(video_id)["thumbnail_path"] == os.path.join(
        "1_Test Job", "1_New Name", "New Name_thumb.jpg"
    )
    assert os.path.getsize(download.path) == 100


def test_download_recovers_partial_folder_under_another_name(isolated_db, videos_base):
    video_id = _seed_video_row(
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
        file_size=len(b"video"),
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_Some Other Name/OldName.mp4"),
        b"video",
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_Some Other Name/OldName_thumb.jpg"),
        b"thumb",
    )

    download = asyncio.run(download_video(video_id))

    assert os.path.isfile(download.path)
    row = _db_row(video_id)
    assert row["file_path"] == os.path.join(
        "1_Test Job", "1_Some Other Name", "OldName.mp4"
    )
    assert row["thumbnail_path"] == os.path.join(
        "1_Test Job", "1_Some Other Name", "OldName_thumb.jpg"
    )


def test_renamed_video_plays_even_when_db_file_path_was_empty(isolated_db, videos_base):
    video_id = _seed_video_row("", None, file_size=len(b"video"))
    folder = os.path.join(videos_base, "1_Test Job", f"{video_id}_Partial")
    _write_file(os.path.join(folder, "Partial.mp4"), b"video")

    renamed = asyncio.run(rename_video(video_id, VideoRenameRequest(name="Recovered")))
    assert renamed["name"] == "Recovered"

    download = asyncio.run(download_video(video_id))
    expected_video = os.path.join("1_Test Job", f"{video_id}_Partial", "Partial.mp4")
    assert os.path.isfile(download.path)
    assert _db_row(video_id)["file_path"] == expected_video


def test_check_endpoint_lazily_recovers_stale_db_path(isolated_db, videos_base):
    video_id = _seed_video_row(
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
        file_size=len(b"video"),
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_New Name/New Name.mp4"),
        b"video",
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_New Name/New Name_thumb.jpg"),
        b"thumb",
    )

    result = asyncio.run(check_video_file(video_id))

    assert result["accessible"] is True
    expected_video = os.path.join("1_Test Job", "1_New Name", "New Name.mp4")
    assert _db_row(video_id)["file_path"] == expected_video


def test_thumbnail_endpoint_lazily_recovers_stale_thumbnail_path(isolated_db, videos_base):
    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )
    # Simulate a partial rename that moved only the thumbnail to the new folder.
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_New Name/OldName_thumb.jpg"),
        b"new-thumb",
    )
    os.remove(os.path.join(videos_base, "1_Test Job/1_OldName/OldName_thumb.jpg"))

    response = asyncio.run(get_video_thumbnail(video_id))

    assert os.path.isfile(response.path)
    expected_thumb = os.path.join(
        "1_Test Job", "1_New Name", "OldName_thumb.jpg"
    )
    assert _db_row(video_id)["thumbnail_path"] == expected_thumb
    assert _db_row(video_id)["file_path"] == "1_Test Job/1_OldName/OldName.mp4"


def test_startup_repair_fixes_broken_and_leaves_healthy_rows(isolated_db, videos_base):
    broken_id = _seed_video_row(
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
        file_size=len(b"video"),
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_New Name/New Name.mp4"),
        b"video",
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_New Name/New Name_thumb.jpg"),
        b"thumb",
    )
    healthy_id = _make_video(
        videos_base,
        "1_Test Job/2_Healthy/Healthy.mp4",
        "1_Test Job/2_Healthy/Healthy_thumb.jpg",
    )

    repaired = repair_all_video_paths()

    assert repaired == 1
    assert _db_row(broken_id)["file_path"] == os.path.join(
        "1_Test Job", "1_New Name", "New Name.mp4"
    )
    assert _db_row(broken_id)["thumbnail_path"] == os.path.join(
        "1_Test Job", "1_New Name", "New Name_thumb.jpg"
    )
    assert _db_row(healthy_id)["file_path"] == "1_Test Job/2_Healthy/Healthy.mp4"


def test_startup_repair_finds_thumbnail_missing_from_db_for_intact_video(
    isolated_db, videos_base,
):
    video_id = _seed_video_row(
        "1_Test Job/1_OldName/OldName.mp4",
        None,
        file_size=len(b"video"),
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_OldName/OldName.mp4"),
        b"video",
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_OldName/OldName_thumb.jpg"),
        b"thumb",
    )

    repaired = repair_all_video_paths()

    assert repaired == 1
    row = _db_row(video_id)
    assert row["file_path"] == "1_Test Job/1_OldName/OldName.mp4"
    assert row["thumbnail_path"] == os.path.join(
        "1_Test Job", "1_OldName", "OldName_thumb.jpg"
    )


def test_download_recovery_never_steals_sibling_video_in_legacy_job_folder(
    isolated_db, videos_base,
):
    video_id = _seed_video_row(
        "1_Test Job/OldName.mp4",
        "1_Test Job/OldName_thumb.jpg",
        file_size=len(b"video"),
    )
    # Another video sits directly in the same legacy job folder; its name does
    # not match the broken row's filename so it must never be adopted.
    _write_file(
        os.path.join(videos_base, "1_Test Job/Other.mp4"),
        b"other",
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/Other_thumb.jpg"),
        b"other-thumb",
    )

    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(download_video(video_id))

    assert excinfo.value.status_code == 404
    row = _db_row(video_id)
    assert row["file_path"] == "1_Test Job/OldName.mp4"
    assert row["thumbnail_path"] == "1_Test Job/OldName_thumb.jpg"


@pytest.mark.parametrize(
    "file_path,thumb_path",
    [
        ("OldName.mp4", "OldName_thumb.jpg"),
        ("1_Test Job/OldName.mp4", "1_Test Job/OldName_thumb.jpg"),
    ],
)
def test_rename_legacy_layouts_keeps_files_in_place_and_playable(
    isolated_db, videos_base, file_path, thumb_path,
):
    video_id = _make_video(videos_base, file_path, thumb_path)

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="Flat Rename")))

    assert result["name"] == "Flat Rename"
    assert result["file_path"] == file_path
    assert result["thumbnail_path"] == thumb_path
    row = _db_row(video_id)
    assert row["name"] == "Flat Rename"
    assert row["file_path"] == file_path
    assert row["thumbnail_path"] == thumb_path
    assert os.path.isfile(os.path.join(videos_base, file_path))
    download = asyncio.run(download_video(video_id))
    assert os.path.isfile(download.path)
    assert not os.path.exists(os.path.join(videos_base, "1_Flat Rename"))


def test_rename_succeeds_even_when_video_file_is_missing(isolated_db, videos_base):
    """Display rename is metadata-only; it must not fail because files are gone."""
    video_id = _seed_video_row("1_Test Job/1_Missing/Missing.mp4", None, file_size=10)

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="Renamed")))

    assert result["name"] == "Renamed"
    row = _db_row(video_id)
    assert row["name"] == "Renamed"
    assert row["file_path"] == "1_Test Job/1_Missing/Missing.mp4"


def test_rename_rejects_empty_invalid_overlong_and_missing(isolated_db, videos_base):
    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
    )

    for bad_name in ("", "   ", "///***"):
        with pytest.raises(HTTPException) as excinfo:
            asyncio.run(rename_video(video_id, VideoRenameRequest(name=bad_name)))
        assert excinfo.value.status_code == 400

    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(rename_video(video_id, VideoRenameRequest(name="a" * 300)))
    assert excinfo.value.status_code == 400
    assert "too long" in excinfo.value.detail.lower()

    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(rename_video(video_id + 999, VideoRenameRequest(name="Valid")))
    assert excinfo.value.status_code == 404
    assert _db_row(video_id)["name"] == "OldName"
