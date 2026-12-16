"""Per-job storage quotas and the disk-space guard."""
import os
from datetime import timedelta

from backend.database import get_db
from backend.services import disk_guard
from backend.services.retention import purge_job_to_quota
from backend.utils import get_now, to_iso

from conftest import insert_job

MB = 1024 * 1024


def _make_capture_file(captures_base, job_id, name, size=1024):
    folder = os.path.join(captures_base, f"{job_id}_quota")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name)
    with open(path, "wb") as handle:
        handle.write(b"x" * size)
    return os.path.relpath(path, captures_base)


def _insert_capture(conn, job_id, rel_path, captured_at, size=1024, favorite=0):
    conn.execute(
        "INSERT INTO captures (job_id, file_path, file_size, captured_at, is_favorite) "
        "VALUES (?, ?, ?, ?, ?)",
        (job_id, rel_path, size, to_iso(captured_at), favorite),
    )


def _setup_job(now, captures_base, count, size=1024, favorite_first=False):
    with get_db() as conn:
        job_id = insert_job(conn, capture_path=f"{1}_quota")
        for i in range(count):
            rel = _make_capture_file(captures_base, job_id, f"cap_{i}.jpg", size)
            _insert_capture(
                conn, job_id, rel,
                now - timedelta(minutes=count - i),  # cap 0 oldest
                size=size,
                favorite=1 if (favorite_first and i == 0) else 0,
            )
        cursor = conn.cursor()
        job = dict(cursor.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())
    return job


def _job_size(job_id):
    with get_db() as conn:
        return conn.execute(
            "SELECT COALESCE(SUM(file_size), 0) FROM captures WHERE job_id = ?", (job_id,)
        ).fetchone()[0]


def test_quota_off_is_a_noop(isolated_db, captures_base):
    now = get_now()
    job = _setup_job(now, captures_base, 3)
    result = purge_job_to_quota(job, now)
    assert result["deleted"] == 0


def test_quota_trims_oldest_until_under_limit(isolated_db, captures_base):
    now = get_now()
    # 5 x 1 MB captures, quota 2 MB -> the 3 oldest go
    job = _setup_job(now, captures_base, 5, size=MB)
    with get_db() as conn:
        conn.execute("UPDATE jobs SET storage_quota_mb = 2 WHERE id = ?", (job["id"],))
        job = dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job["id"],)).fetchone())

    result = purge_job_to_quota(job, now)

    assert result["deleted"] == 3
    assert _job_size(job["id"]) <= 2 * MB

    with get_db() as conn:
        remaining = [
            row[0] for row in conn.execute(
                "SELECT file_path FROM captures WHERE job_id = ? ORDER BY captured_at", (job["id"],)
            ).fetchall()
        ]
        stats = conn.execute(
            "SELECT capture_count, storage_size FROM jobs WHERE id = ?", (job["id"],)
        ).fetchone()

    assert len(remaining) == 2
    assert all("cap_4" in r or "cap_3" in r for r in remaining)
    assert stats[0] == 2 and stats[1] <= 2 * MB


def test_quota_never_deletes_favorites(isolated_db, captures_base):
    now = get_now()
    job = _setup_job(now, captures_base, 5, size=MB, favorite_first=True)
    with get_db() as conn:
        conn.execute("UPDATE jobs SET storage_quota_mb = 2 WHERE id = ?", (job["id"],))
        job = dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job["id"],)).fetchone())

    result = purge_job_to_quota(job, now)

    with get_db() as conn:
        favorite_left = conn.execute(
            "SELECT COUNT(*) FROM captures WHERE job_id = ? AND is_favorite = 1", (job["id"],)
        ).fetchone()[0]
    assert favorite_left == 1
    # 1 MB favorite + newest 1 MB are under quota already once the middle is gone
    assert result["deleted"] == 3


def test_quota_protects_frames_a_pending_build_needs(isolated_db, captures_base):
    now = get_now()
    job = _setup_job(now, captures_base, 4, size=MB)
    # Build covers (last_auto_build_at, now]: anything after it must survive
    last_build = now - timedelta(minutes=2.5)
    with get_db() as conn:
        conn.execute(
            "UPDATE jobs SET storage_quota_mb = 1, auto_build_enabled = 1, last_auto_build_at = ? "
            "WHERE id = ?",
            (to_iso(last_build), job["id"]),
        )
        job = dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job["id"],)).fetchone())

    result = purge_job_to_quota(job, now)

    assert result["deleted"] == 2  # only the two oldest (before last build)
    with get_db() as conn:
        oldest = conn.execute(
            "SELECT MIN(captured_at) FROM captures WHERE job_id = ?", (job["id"],)
        ).fetchone()[0]
    assert oldest >= to_iso(last_build)


def test_quota_runs_during_auto_build_but_protects_pending_frames(isolated_db, captures_base):
    """The nightly build must not freeze quota cleanup: the frames it renders
    are newer than last_auto_build_at and stay protected regardless."""
    now = get_now()
    job = _setup_job(now, captures_base, 4, size=MB)
    last_build = now - timedelta(minutes=2.5)
    with get_db() as conn:
        conn.execute(
            "UPDATE jobs SET storage_quota_mb = 1, auto_build_enabled = 1, "
            "last_auto_build_at = ?, auto_build_in_progress = 1 WHERE id = ?",
            (to_iso(last_build), job["id"]),
        )
        conn.execute(
            """INSERT INTO processed_videos (job_id, job_name, name, file_path, file_size,
                   resolution, framerate, quality, total_frames, duration_seconds,
                   status, build_source, created_at)
               VALUES (?, 'quota', 'v', '', 0, '1920x1080', 30, 'medium', 0, 0,
                       'processing', 'auto', ?)""",
            (job["id"], to_iso(now)),
        )
        job = dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job["id"],)).fetchone())

    result = purge_job_to_quota(job, now)

    assert result["deleted"] == 2  # only the two oldest (before last build)
    with get_db() as conn:
        oldest = conn.execute(
            "SELECT MIN(captured_at) FROM captures WHERE job_id = ?", (job["id"],)
        ).fetchone()[0]
    assert oldest >= to_iso(last_build)


def test_disk_guard_settings_and_threshold(isolated_db, tmp_path):
    assert disk_guard.get_min_free_gb() == 0.0
    assert disk_guard.disk_is_low(str(tmp_path)) is False  # disabled

    disk_guard.set_min_free_gb(5.5)
    assert disk_guard.get_min_free_gb() == 5.5  # cache invalidated on save

    # An absurd threshold must trip the guard; a tiny one must not
    disk_guard.set_min_free_gb(10 ** 9)
    assert disk_guard.disk_is_low(str(tmp_path)) is True
    disk_guard.set_min_free_gb(0.000001)
    assert disk_guard.disk_is_low(str(tmp_path)) is False
