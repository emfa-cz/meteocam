"""Regression tests for renaming a built timelapse (PATCH /api/videos/{id}).

Renaming used to move the video folder with a bare ``os.rename`` and let any
``OSError`` escape. Starlette renders such an unhandled exception as a
plain-text ``Internal Server Error``, which the web UI's ``apiRequest`` turns
into a generic "Unknown error" toast. On the NFS/SMB/Docker-bind mounts
self-hosters commonly keep ``/timelapses`` on, a directory ``rename`` can also
fail with EXDEV/EBUSY even though the operation is perfectly valid.

These tests pin the fixed behaviour at the service layer:

* a normal rename moves the folder and both files and updates the DB row;
* a directory ``rename`` that fails with EXDEV still succeeds (copy fallback);
* a legacy flat file layout no longer tries to move the timelapses root;
* an over-long name is a clear 400, not an opaque 500.
"""
import asyncio
import os

import pytest
from fastapi import HTTPException

from backend.database import get_db
from backend.routers.videos import VideoRenameRequest, rename_video

from conftest import insert_job


def _insert_video(conn, job_id, name, file_path, thumbnail_path=None):
    conn.execute(
        """
        INSERT INTO processed_videos (
            job_id, job_name, name, file_path, file_size, resolution, framerate,
            quality, total_frames, duration_seconds, status, created_at, thumbnail_path
        ) VALUES (?, 'Test Job', ?, ?, 123, '1920x1080', 30, 'high', 100, 10,
                  'completed', '2026-01-01T00:00:00+00:00', ?)
        """,
        (job_id, name, file_path, thumbnail_path),
    )
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def _write_video_files(videos_base, file_path, with_thumb=True):
    folder = os.path.join(videos_base, os.path.dirname(file_path))
    os.makedirs(folder, exist_ok=True)
    base = os.path.splitext(os.path.basename(file_path))[0]
    with open(os.path.join(folder, os.path.basename(file_path)), "wb") as handle:
        handle.write(b"video")
    if with_thumb:
        with open(os.path.join(folder, f"{base}_thumb.jpg"), "wb") as handle:
            handle.write(b"thumb")


def _make_video(videos_base, file_path, thumbnail_path=None):
    """Seed a job + completed video row and its on-disk files."""
    with get_db() as conn:
        job_id = insert_job(conn, name="Test Job", capture_path="1_Test Job")
        video_id = _insert_video(conn, job_id, "OldName", file_path, thumbnail_path)
    _write_video_files(videos_base, file_path, with_thumb=thumbnail_path is not None)
    return video_id


def test_rename_moves_folder_and_files(isolated_db, videos_base):
    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))

    assert result["name"] == "New Name"
    expected_dir = os.path.join("1_Test Job", "1_New Name")
    assert result["file_path"] == os.path.join(expected_dir, "New Name.mp4")
    assert result["thumbnail_path"] == os.path.join(expected_dir, "New Name_thumb.jpg")
    assert os.path.isfile(os.path.join(videos_base, result["file_path"]))
    assert os.path.isfile(os.path.join(videos_base, result["thumbnail_path"]))
    # The old folder is gone.
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job", "1_OldName"))


def test_rename_survives_cross_device_directory_move(isolated_db, videos_base, monkeypatch):
    """NFS/SMB/bind mounts can reject a directory rename with EXDEV."""
    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )

    real_rename = os.rename

    def _exdev_for_dirs(src, dst):
        if os.path.isdir(src):
            raise OSError(18, "Invalid cross-device link")
        return real_rename(src, dst)

    monkeypatch.setattr(os, "rename", _exdev_for_dirs)

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="Cross Dev")))

    assert os.path.isfile(os.path.join(videos_base, result["file_path"]))
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job", "1_OldName"))


def test_rename_handles_legacy_flat_layout(isolated_db, videos_base):
    """A pre-folder-layout row (file at the timelapses root) must not move the root."""
    video_id = _make_video(videos_base, "OldName.mp4")

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="Flat Rename")))

    expected_dir = "1_Flat Rename"
    assert result["file_path"] == os.path.join(expected_dir, "Flat Rename.mp4")
    assert os.path.isfile(os.path.join(videos_base, result["file_path"]))
    # The timelapses root still exists and the loose file is gone.
    assert os.path.isdir(videos_base)
    assert not os.path.exists(os.path.join(videos_base, "OldName.mp4"))


def test_rename_migrates_legacy_job_folder_layout(isolated_db, videos_base):
    """A file sitting directly in the job folder moves into its own folder.

    The job folder itself must never be renamed, even for the legacy layout.
    """
    video_id = _make_video(videos_base, "1_Test Job/OldName.mp4")

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="Job Legacy")))

    assert result["file_path"] == os.path.join("1_Test Job", "1_Job Legacy", "Job Legacy.mp4")
    assert os.path.isfile(os.path.join(videos_base, result["file_path"]))
    # The job folder is intact.
    assert os.path.isdir(os.path.join(videos_base, "1_Test Job"))
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job", "OldName.mp4"))


def test_rename_rejects_overlong_name(isolated_db, videos_base):
    video_id = _make_video(videos_base, "1_Test Job/1_OldName/OldName.mp4")

    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(rename_video(video_id, VideoRenameRequest(name="a" * 300)))

    assert excinfo.value.status_code == 400
    assert "too long" in excinfo.value.detail.lower()


def _seed_video_row(file_path, thumbnail_path=None):
    """Seed a job + completed video row without writing any files."""
    with get_db() as conn:
        job_id = insert_job(conn, name="Test Job", capture_path="1_Test Job")
        return _insert_video(conn, job_id, "OldName", file_path, thumbnail_path)


def _write_named_files(folder, video_name, thumb_name=None):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, video_name), "wb") as handle:
        handle.write(b"video")
    if thumb_name:
        with open(os.path.join(folder, thumb_name), "wb") as handle:
            handle.write(b"thumb")


def test_rename_recovers_when_folder_already_moved(isolated_db, videos_base):
    """A prior failed rename left the folder moved but files/DB with old names."""
    video_id = _seed_video_row(
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )
    _write_named_files(
        os.path.join(videos_base, "1_Test Job", "1_New Name"),
        "OldName.mp4",
        "OldName_thumb.jpg",
    )

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))

    expected_dir = os.path.join("1_Test Job", "1_New Name")
    assert result["file_path"] == os.path.join(expected_dir, "New Name.mp4")
    assert result["thumbnail_path"] == os.path.join(expected_dir, "New Name_thumb.jpg")
    assert os.path.isfile(os.path.join(videos_base, result["file_path"]))
    assert os.path.isfile(os.path.join(videos_base, result["thumbnail_path"]))
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job", "1_OldName"))


def test_rename_recovers_when_folder_and_files_already_renamed(isolated_db, videos_base):
    """Re-running a rename that already moved folder+files adopts the result.

    This is the state a timelapse is left in if a previous rename moved the
    folder and files but the DB update/commit failed: the card 404s and a retry
    used to fail with "folder already exists".
    """
    video_id = _seed_video_row(
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )
    _write_named_files(
        os.path.join(videos_base, "1_Test Job", "1_New Name"),
        "New Name.mp4",
        "New Name_thumb.jpg",
    )

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))

    expected_dir = os.path.join("1_Test Job", "1_New Name")
    assert result["name"] == "New Name"
    assert result["file_path"] == os.path.join(expected_dir, "New Name.mp4")
    assert result["thumbnail_path"] == os.path.join(expected_dir, "New Name_thumb.jpg")
    assert os.path.isfile(os.path.join(videos_base, result["file_path"]))
    assert os.path.isfile(os.path.join(videos_base, result["thumbnail_path"]))


def test_rename_merges_duplicate_dest_folder_instead_of_409(isolated_db, videos_base):
    """Both old and destination folders can exist after an interrupted copy."""
    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )
    # Simulate a cross-device copy that copied the folder but failed before
    # deleting the source: both old and new folders now exist.
    _write_named_files(
        os.path.join(videos_base, "1_Test Job", "1_New Name"),
        "OldName.mp4",
        "OldName_thumb.jpg",
    )

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))

    expected_dir = os.path.join("1_Test Job", "1_New Name")
    assert result["file_path"] == os.path.join(expected_dir, "New Name.mp4")
    assert os.path.isfile(os.path.join(videos_base, result["file_path"]))
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job", "1_OldName"))
    assert sorted(os.listdir(os.path.join(videos_base, "1_Test Job", "1_New Name"))) == [
        "New Name.mp4",
        "New Name_thumb.jpg",
    ]


def test_rename_adopts_partial_folder_under_a_different_name(isolated_db, videos_base):
    """Recover a partial rename whose folder was moved to another old target."""
    video_id = _seed_video_row(
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )
    _write_named_files(
        os.path.join(videos_base, "1_Test Job", "1_Some Other Name"),
        "OldName.mp4",
        "OldName_thumb.jpg",
    )

    result = asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))

    assert result["file_path"] == os.path.join("1_Test Job", "1_New Name", "New Name.mp4")
    assert os.path.isfile(os.path.join(videos_base, result["file_path"]))
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job", "1_Some Other Name"))


def test_rename_rolls_back_files_when_database_commit_fails(isolated_db, videos_base, monkeypatch):
    """A DB update/commit failure must restore the old folder and file names."""
    from contextlib import contextmanager
    from backend.routers import videos as videos_router

    video_id = _make_video(
        videos_base,
        "1_Test Job/1_OldName/OldName.mp4",
        "1_Test Job/1_OldName/OldName_thumb.jpg",
    )

    @contextmanager
    def failing_commit_db():
        with get_db() as conn:
            class _FailingCommitConn:
                def cursor(self):
                    return conn.cursor()

                def commit(self):
                    raise RuntimeError("database is locked")

            yield _FailingCommitConn()

    monkeypatch.setattr(videos_router, "get_db", failing_commit_db)

    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(rename_video(video_id, VideoRenameRequest(name="New Name")))

    assert excinfo.value.status_code == 500
    # The folder and filenames are back where the DB row still points.
    assert os.path.isfile(os.path.join(videos_base, "1_Test Job/1_OldName/OldName.mp4"))
    assert os.path.isfile(os.path.join(videos_base, "1_Test Job/1_OldName/OldName_thumb.jpg"))
    assert not os.path.exists(os.path.join(videos_base, "1_Test Job", "1_New Name"))
    with get_db() as conn:
        row = conn.execute(
            "SELECT name, file_path FROM processed_videos WHERE id = ?", (video_id,)
        ).fetchone()
    assert row["name"] == "OldName"
    assert row["file_path"] == "1_Test Job/1_OldName/OldName.mp4"
