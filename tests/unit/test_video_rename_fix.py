"""Regression tests for renaming a built timelapse (PATCH /api/videos/{id}).

A rename must update the display name in the database AND rename the video
folder/files/thumbnail on disk, while never:

* copying the multi-hundred-MB video across the filesystem (only atomic
  same-directory ``os.rename`` calls are allowed, offloaded from the event loop);
* leaving the DB pointing at a missing/partial file if disk or DB fails;
* failing/hanging on stale, duplicated, or partially renamed states left by
  earlier versions — those are recovered and consolidated instead;
* touching sibling videos in legacy shared job folders.

The read-only path recovery used by playback/download/startup is also pinned.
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
from backend.services.video_rename_service import (
    VideoRenameStorageError,
    reconcile_all_video_disk_names,
)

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


def _seed_video_row(file_path, thumbnail_path=None, file_size=123, name="OldName",
                    status="completed"):
    """Seed a job + video row without writing any files."""
    with get_db() as conn:
        job_id = insert_job(conn, name="Test Job", capture_path="1_Test Job")
        return _insert_video(
            conn, job_id, name, file_path, thumbnail_path,
            file_size=file_size, status=status,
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
                content=b"video", thumb_content=b"thumb", name="OldName"):
    size = len(content)
    video_id = _seed_video_row(file_path, thumb_path, file_size=size, name=name)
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


def _set_paths(video_id, file_path, thumbnail_path):
    with get_db() as conn:
        conn.execute(
            "UPDATE processed_videos SET file_path = ?, thumbnail_path = ? WHERE id = ?",
            (file_path, thumbnail_path, video_id),
        )


def _rel(*parts):
    return os.path.join(*parts)


def _norm(path):
    return os.path.normcase(os.path.normpath(path))


def test_rename_moves_folder_files_and_thumbnail_on_disk_without_copying(
    isolated_db, videos_base, monkeypatch,
):
    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )

    # Only atomic same-filesystem renames: never copy/move the video data.
    def _forbidden(*args, **kwargs):
        raise AssertionError("rename must not copy/move video data")

    monkeypatch.setattr(shutil, "move", _forbidden)
    monkeypatch.setattr(shutil, "copy2", _forbidden)
    monkeypatch.setattr(shutil, "copyfile", _forbidden)
    monkeypatch.setattr(shutil, "copytree", _forbidden)

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))

    assert result["name"] == "New Name"
    expected_file = _rel("1_Test Job", "1_New Name", "New Name.mp4")
    expected_thumb = _rel("1_Test Job", "1_New Name", "New Name_thumb.jpg")
    assert result["file_path"] == expected_file
    assert result["thumbnail_path"] == expected_thumb
    row = _db_row(video_id)
    assert row["name"] == "New Name"
    assert row["file_path"] == expected_file
    assert row["thumbnail_path"] == expected_thumb
    assert os.path.isfile(os.path.join(videos_base, expected_file))
    assert os.path.isfile(os.path.join(videos_base, expected_thumb))
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job/1_OldName"))
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job/1_New Name/OldName.mp4"))
    assert not os.path.exists(
        os.path.join(videos_base, "1_Test Job/1_New Name/OldName_thumb.jpg")
    )

    download = asyncio.run(download_video(video_id))
    assert os.path.isfile(download.path)
    assert os.path.normpath(download.path) == os.path.normpath(
        os.path.join(videos_base, expected_file)
    )


def test_rename_sanitizes_on_disk_names_but_keeps_display_name(isolated_db, videos_base):
    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="New (test)")))

    assert result["name"] == "New (test)"
    expected_file = _rel("1_Test Job", "1_New test", "New test.mp4")
    assert result["file_path"] == expected_file
    assert _db_row(video_id)["file_path"] == expected_file
    assert os.path.isfile(os.path.join(videos_base, expected_file))


def test_rename_same_name_syncs_disk_state_left_by_metadata_only_version(isolated_db, videos_base):
    """Repeating the current name repairs files left unrenamed by 5.16.3."""
    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
        name="New Name",
    )
    with get_db() as conn:
        conn.execute(
            "UPDATE processed_videos SET file_path = ?, thumbnail_path = ? WHERE id = ?",
            (
                "1_Test Job/1_OldName/OldName.mp4",
                "1_Test Job/1_OldName/OldName_thumb.jpg",
                video_id,
            ),
        )

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))

    assert result["name"] == "New Name"
    expected_file = _rel("1_Test Job", "1_New Name", "New Name.mp4")
    expected_thumb = _rel("1_Test Job", "1_New Name", "New Name_thumb.jpg")
    assert result["file_path"] == expected_file
    assert result["thumbnail_path"] == expected_thumb
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job/1_OldName"))
    assert os.path.isfile(os.path.join(videos_base, expected_file))


def test_rename_saves_even_when_video_file_is_stale_and_download_then_recovers(
    isolated_db, videos_base,
):
    """A broken row from an old partial rename heals immediately on rename."""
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
    expected_video = _rel("1_Test Job", "1_New Name", "New Name.mp4")
    expected_thumb = _rel("1_Test Job", "1_New Name", "New Name_thumb.jpg")
    assert result["name"] == "New Name"
    assert result["file_path"] == expected_video
    assert result["thumbnail_path"] == expected_thumb
    row = _db_row(video_id)
    assert row["name"] == "New Name"
    assert row["file_path"] == expected_video
    assert row["thumbnail_path"] == expected_thumb

    download = asyncio.run(download_video(video_id))
    assert os.path.isfile(download.path)
    assert os.path.normpath(download.path) == os.path.normpath(
        os.path.join(videos_base, expected_video)
    )


def test_rename_recovers_folder_left_under_another_name(isolated_db, videos_base):
    video_id = _seed_video_row(
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
        file_size=len(b"video"),
        name="OldName",
    )
    # A previous broken attempt left both a partial old copy and a complete
    # copy in a folder with yet another name.
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_OldName/OldName.mp4"),
        b"x" * 10,
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_Mid Name/OldName.mp4"),
        b"video",
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_Mid Name/OldName_thumb.jpg"),
        b"thumb",
    )

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="Final Name")))

    expected_file = _rel("1_Test Job", "1_Final Name", "Final Name.mp4")
    expected_thumb = _rel("1_Test Job", "1_Final Name", "Final Name_thumb.jpg")
    assert result["file_path"] == expected_file
    assert result["thumbnail_path"] == expected_thumb
    assert os.path.getsize(os.path.join(videos_base, expected_file)) == len(b"video")
    assert os.path.isfile(os.path.join(videos_base, expected_thumb))
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job/1_OldName"))
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job/1_Mid Name"))


def test_rename_consolidates_existing_partial_target_folder(isolated_db, videos_base):
    video_id = _seed_video_row(
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
        file_size=100,
        name="OldName",
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_OldName/OldName.mp4"),
        b"v" * 100,
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_OldName/OldName_thumb.jpg"),
        b"thumb",
    )
    # Target folder already exists with a partial copy and partial thumbnail
    # left by an interrupted old rename.
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_Final Name/Final Name.mp4"),
        b"x" * 10,
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_Final Name/Final Name_thumb.jpg"),
        b"t",
    )

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="Final Name")))

    expected_file = _rel("1_Test Job", "1_Final Name", "Final Name.mp4")
    expected_thumb = _rel("1_Test Job", "1_Final Name", "Final Name_thumb.jpg")
    assert result["file_path"] == expected_file
    assert result["thumbnail_path"] == expected_thumb
    assert os.path.getsize(os.path.join(videos_base, expected_file)) == 100
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job/1_OldName"))
    assert sorted(os.listdir(os.path.join(videos_base, "1_Test Job/1_Final Name"))) == [
        "Final Name.mp4", "Final Name_thumb.jpg",
    ]


def test_rename_adopts_complete_existing_target_and_removes_partial_old_folder(
    isolated_db, videos_base,
):
    video_id = _seed_video_row(
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
        file_size=100,
        name="OldName",
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_OldName/OldName.mp4"),
        b"x" * 10,
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_Final Name/Final Name.mp4"),
        b"v" * 100,
    )
    _write_file(
        os.path.join(videos_base, "1_Test Job/1_Final Name/Final Name_thumb.jpg"),
        b"thumb",
    )

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="Final Name")))

    expected_file = _rel("1_Test Job", "1_Final Name", "Final Name.mp4")
    assert result["file_path"] == expected_file
    assert os.path.getsize(os.path.join(videos_base, expected_file)) == 100
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job/1_OldName"))


def test_rename_does_not_touch_sibling_video_folders(isolated_db, videos_base):
    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )
    sibling_file = _rel("1_Test Job", "7_OtherVideo", "OtherVideo.mp4")
    sibling_thumb = _rel("1_Test Job", "7_OtherVideo", "OtherVideo_thumb.jpg")
    _write_file(os.path.join(videos_base, sibling_file), b"other")
    _write_file(os.path.join(videos_base, sibling_thumb), b"other-thumb")

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))

    assert _norm(result["file_path"]) == _norm(
        _rel("1_Test Job", "1_New Name", "New Name.mp4")
    )
    assert os.path.isfile(os.path.join(videos_base, sibling_file))
    assert os.path.isfile(os.path.join(videos_base, sibling_thumb))
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job/1_OldName"))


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

    expected_video = _rel("1_Test Job", "1_New Name", "OldName.mp4")
    expected_thumb = _rel("1_Test Job", "1_New Name", "OldName_thumb.jpg")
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

    expected_video = _rel("1_Test Job", "1_New Name", "New Name.mp4")
    assert _db_row(video_id)["file_path"] == expected_video
    assert _db_row(video_id)["thumbnail_path"] == _rel(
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
    assert row["file_path"] == _rel(
        "1_Test Job", "1_Some Other Name", "OldName.mp4"
    )
    assert row["thumbnail_path"] == _rel(
        "1_Test Job", "1_Some Other Name", "OldName_thumb.jpg"
    )


def test_renamed_video_plays_even_when_db_file_path_was_empty(isolated_db, videos_base):
    video_id = _seed_video_row("", None, file_size=len(b"video"))
    folder = os.path.join(videos_base, "1_Test Job", f"{video_id}_Partial")
    _write_file(os.path.join(folder, "Partial.mp4"), b"video")

    renamed = asyncio.run(rename_video(video_id, VideoRenameRequest(name="Recovered")))

    assert renamed["name"] == "Recovered"
    expected_video = _rel("1_Test Job", f"{video_id}_Recovered", "Recovered.mp4")
    assert renamed["file_path"] == expected_video
    download = asyncio.run(download_video(video_id))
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
    expected_video = _rel("1_Test Job", "1_New Name", "New Name.mp4")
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
    expected_thumb = _rel("1_Test Job", "1_New Name", "OldName_thumb.jpg")
    row = _db_row(video_id)
    assert os.path.normpath(row["thumbnail_path"]) == os.path.normpath(expected_thumb)
    assert os.path.normpath(row["file_path"]) == os.path.normpath(
        "1_Test Job/1_OldName/OldName.mp4"
    )


def test_startup_reconcile_repairs_app_renamed_video_with_existing_target_folder(
    isolated_db, videos_base,
):
    """The real-world state left by earlier rename attempts: DB display name is
    new, old folder still holds the video, target folder exists with a stale
    partial copy and old-style name."""
    video_id = _seed_video_row("", None, file_size=len(b"video"),
                               name="cb-jz_auto_20261216 fog")
    old_dir = _rel("5_cb-jz", f"{video_id}_cb-jz_auto_20261216")
    target_dir = _rel("5_cb-jz", f"{video_id}_cb-jz_auto_20261216 fog")
    old_file = _rel(old_dir, "cb-jz_auto_20261216.mp4")
    old_thumb = _rel(old_dir, "cb-jz_auto_20261216_thumb.jpg")
    _set_paths(video_id, old_file, old_thumb)
    _write_file(os.path.join(videos_base, old_file), b"video")
    _write_file(os.path.join(videos_base, old_thumb), b"thumb")
    # Target folder created by an earlier partial rename attempt, with a
    # stale partial copy under the old file name.
    _write_file(
        os.path.join(
            videos_base, target_dir, "cb-jz_auto_20261216.mp4"
        ),
        b"x" * 3,
    )

    repaired = reconcile_all_video_disk_names()

    assert repaired == 1
    expected_file = _rel(target_dir, "cb-jz_auto_20261216 fog.mp4")
    expected_thumb = _rel(target_dir, "cb-jz_auto_20261216 fog_thumb.jpg")
    row = _db_row(video_id)
    assert _norm(row["file_path"]) == _norm(expected_file)
    assert _norm(row["thumbnail_path"]) == _norm(expected_thumb)
    assert os.path.getsize(os.path.join(videos_base, expected_file)) == len(b"video")
    assert os.path.isfile(os.path.join(videos_base, expected_thumb))
    assert sorted(os.listdir(os.path.join(videos_base, target_dir))) == [
        "cb-jz_auto_20261216 fog.mp4",
        "cb-jz_auto_20261216 fog_thumb.jpg",
    ]
    assert not os.path.exists(os.path.join(videos_base, old_dir))
    assert reconcile_all_video_disk_names() == 0


def test_startup_reconcile_removes_stale_duplicate_folder_for_canonical_row(
    isolated_db, videos_base,
):
    """If an old version already wrote the canonical DB paths but left an old
    duplicate folder behind, the next startup reconcile removes the duplicate
    without touching the canonical video."""
    video_id = _seed_video_row("", None, file_size=len(b"video"),
                               name="cb-jz_auto_20261216 fog")
    canonical_dir = _rel("5_cb-jz", f"{video_id}_cb-jz_auto_20261216 fog")
    canonical_file = _rel(canonical_dir, "cb-jz_auto_20261216 fog.mp4")
    canonical_thumb = _rel(canonical_dir, "cb-jz_auto_20261216 fog_thumb.jpg")
    stale_dir = _rel("5_cb-jz", f"{video_id}_cb-jz_auto_20261216")
    _set_paths(video_id, canonical_file, canonical_thumb)
    _write_file(os.path.join(videos_base, canonical_file), b"video")
    _write_file(os.path.join(videos_base, canonical_thumb), b"thumb")
    _write_file(
        os.path.join(videos_base, stale_dir, "cb-jz_auto_20261216.mp4"),
        b"old-copy",
    )
    _write_file(
        os.path.join(videos_base, stale_dir, "cb-jz_auto_20261216_thumb.jpg"),
        b"old-thumb",
    )

    repaired = reconcile_all_video_disk_names()

    assert repaired == 1
    assert os.path.isfile(os.path.join(videos_base, canonical_file))
    assert _db_row(video_id)["name"] == "cb-jz_auto_20261216 fog"
    assert not os.path.exists(os.path.join(videos_base, stale_dir))
    assert reconcile_all_video_disk_names() == 0


def test_rename_same_name_removes_stale_duplicate_folder(isolated_db, videos_base):
    video_id = _seed_video_row("", None, file_size=len(b"video"),
                               name="New Name")
    canonical_dir = _rel("5_cb-jz", f"{video_id}_New Name")
    canonical_file = _rel(canonical_dir, "New Name.mp4")
    canonical_thumb = _rel(canonical_dir, "New Name_thumb.jpg")
    stale_dir = _rel("5_cb-jz", f"{video_id}_OldName")
    _set_paths(video_id, canonical_file, canonical_thumb)
    _write_file(os.path.join(videos_base, canonical_file), b"video")
    _write_file(os.path.join(videos_base, canonical_thumb), b"thumb")
    _write_file(os.path.join(videos_base, stale_dir, "OldName.mp4"), b"old")
    _write_file(os.path.join(videos_base, stale_dir, "OldName_thumb.jpg"), b"old-thumb")

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))

    assert result["file_path"] == canonical_file
    assert os.path.isfile(os.path.join(videos_base, canonical_file))
    assert not os.path.exists(os.path.join(videos_base, stale_dir))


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
    broken_row = _db_row(broken_id)
    assert os.path.normpath(broken_row["file_path"]) == os.path.normpath(
        _rel("1_Test Job", "1_New Name", "New Name.mp4")
    )
    assert os.path.normpath(broken_row["thumbnail_path"]) == os.path.normpath(
        _rel("1_Test Job", "1_New Name", "New Name_thumb.jpg")
    )
    assert os.path.normpath(_db_row(healthy_id)["file_path"]) == os.path.normpath(
        _rel("1_Test Job", "2_Healthy", "Healthy.mp4")
    )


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
    assert os.path.normpath(row["file_path"]) == os.path.normpath(
        _rel("1_Test Job", "1_OldName", "OldName.mp4")
    )
    assert os.path.normpath(row["thumbnail_path"]) == os.path.normpath(
        _rel("1_Test Job", "1_OldName", "OldName_thumb.jpg")
    )


def test_startup_reconcile_renames_app_only_renamed_video_and_is_idempotent(
    isolated_db, videos_base,
):
    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
        name="New Name",
    )
    with get_db() as conn:
        conn.execute(
            "UPDATE processed_videos SET file_path = ?, thumbnail_path = ? WHERE id = ?",
            (
                "1_Test Job/1_OldName/OldName.mp4",
                "1_Test Job/1_OldName/OldName_thumb.jpg",
                video_id,
            ),
        )

    repaired = reconcile_all_video_disk_names()

    assert repaired == 1
    expected_file = _rel("1_Test Job", "1_New Name", "New Name.mp4")
    assert _db_row(video_id)["file_path"] == expected_file
    assert os.path.isfile(os.path.join(videos_base, expected_file))
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job/1_OldName"))
    assert reconcile_all_video_disk_names() == 0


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
    "file_path,thumb_path,expected_folder",
    [
        ("OldName.mp4", "OldName_thumb.jpg", ["1_Flat Rename"]),
        (
            "1_Test Job/OldName.mp4",
            "1_Test Job/OldName_thumb.jpg",
            ["1_Test Job", "1_Flat Rename"],
        ),
    ],
)
def test_rename_legacy_layouts_migrates_into_dedicated_folder(
    isolated_db, videos_base, file_path, thumb_path, expected_folder,
):
    video_id = _make_video(videos_base, file_path, thumb_path)

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="Flat Rename")))

    assert result["name"] == "Flat Rename"
    expected_video = _rel(*expected_folder, "Flat Rename.mp4")
    expected_thumb = _rel(*expected_folder, "Flat Rename_thumb.jpg")
    assert result["file_path"] == expected_video
    assert result["thumbnail_path"] == expected_thumb
    assert not os.path.exists(os.path.join(videos_base, file_path))
    assert not os.path.exists(os.path.join(videos_base, thumb_path))
    assert os.path.isfile(os.path.join(videos_base, expected_video))
    assert os.path.isfile(os.path.join(videos_base, expected_thumb))
    download = asyncio.run(download_video(video_id))
    assert os.path.isfile(download.path)


def test_rename_falls_back_to_per_file_renames_when_folder_rename_is_busy(
    isolated_db, videos_base, monkeypatch,
):
    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )
    real_rename = os.rename

    def folder_busy_rename(src, dst):
        if os.path.isdir(src):
            raise OSError(16, "Device or resource busy")
        return real_rename(src, dst)

    monkeypatch.setattr(os, "rename", folder_busy_rename)

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))

    expected_file = _rel("1_Test Job", "1_New Name", "New Name.mp4")
    expected_thumb = _rel("1_Test Job", "1_New Name", "New Name_thumb.jpg")
    assert result["file_path"] == expected_file
    assert result["thumbnail_path"] == expected_thumb
    assert os.path.isfile(os.path.join(videos_base, expected_file))
    assert os.path.isfile(os.path.join(videos_base, expected_thumb))
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job/1_OldName"))
    download = asyncio.run(download_video(video_id))
    assert os.path.isfile(download.path)


def test_rename_disk_failure_rolls_back_folder_and_keeps_db(isolated_db, videos_base, monkeypatch):
    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )
    real_rename = os.rename
    calls = {"count": 0}

    def flaky_rename(src, dst):
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError(5, "simulated disk failure")
        return real_rename(src, dst)

    monkeypatch.setattr(os, "rename", flaky_rename)

    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))

    assert excinfo.value.status_code == 500
    assert "disk" in excinfo.value.detail.lower()
    # Both folder and file are back at the DB-referenced old paths.
    assert os.path.isfile(
        os.path.join(videos_base, "1_Test Job/1_OldName/OldName.mp4")
    )
    assert os.path.isfile(
        os.path.join(videos_base, "1_Test Job/1_OldName/OldName_thumb.jpg")
    )
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job/1_New Name"))
    row = _db_row(video_id)
    assert row["name"] == "OldName"
    assert row["file_path"] == "1_Test Job/1_OldName/OldName.mp4"


def test_rename_db_failure_rolls_back_disk_rename(isolated_db, videos_base, monkeypatch):
    from backend.services import video_rename_service

    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )

    def _fail_db(*args, **kwargs):
        raise VideoRenameStorageError("simulated database failure")

    monkeypatch.setattr(video_rename_service, "_update_video_record", _fail_db)

    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))

    assert excinfo.value.status_code == 500
    assert os.path.isfile(
        os.path.join(videos_base, "1_Test Job/1_OldName/OldName.mp4")
    )
    assert os.path.isfile(
        os.path.join(videos_base, "1_Test Job/1_OldName/OldName_thumb.jpg")
    )
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job/1_New Name"))
    assert _db_row(video_id)["name"] == "OldName"


def test_rename_succeeds_even_when_video_file_is_missing(isolated_db, videos_base):
    video_id = _seed_video_row("1_Test Job/1_Missing/Missing.mp4", None, file_size=10)

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="Renamed")))

    assert result["name"] == "Renamed"
    row = _db_row(video_id)
    assert row["name"] == "Renamed"
    assert row["file_path"] == "1_Test Job/1_Missing/Missing.mp4"


def test_rename_processing_video_does_not_move_active_output(isolated_db, videos_base):
    file_path = "1_Test Job/1_Building/Building.mp4"
    video_id = _seed_video_row(file_path, None, file_size=0, status="processing")
    _write_file(os.path.join(videos_base, file_path), b"partial")

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="Renamed")))

    assert result["name"] == "Renamed"
    assert result["file_path"] == file_path
    assert os.path.isfile(os.path.join(videos_base, file_path))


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
