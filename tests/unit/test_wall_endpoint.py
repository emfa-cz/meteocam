"""
Unit coverage for the camera wall listing endpoint (/api/jobs/wall).

The wall needs every job — not just pinned dashboard jobs — plus the identity
of each job's newest snapshot so the browser can swap in fresh frames. The
HTTP side (auth, live updates, SPA route) is covered by the dashboard E2E
scenario; these tests pin down the query's ordering and latest-capture choice.
"""
import asyncio

from backend.database import get_db
from backend.helpers.slug_helpers import RESERVED_SLUGS
from backend.routers.jobs import list_wall_jobs


def _insert_job(conn, job_id, name, slug):
    conn.execute(
        """
        INSERT INTO jobs (
            id, name, url, stream_type, start_datetime, interval_seconds,
            framerate, capture_path, naming_pattern, slug, created_at, updated_at
        ) VALUES (?, ?, 'http://example.invalid/stream.jpg', 'http',
                  '2026-01-01T00:00:00+00:00', 60, 1, '', '{count}', ?,
                  '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')
        """,
        (job_id, name, slug),
    )


def _insert_capture(conn, job_id, file_path, captured_at):
    cursor = conn.execute(
        """
        INSERT INTO captures (job_id, file_path, file_size, captured_at)
        VALUES (?, ?, 100, ?)
        """,
        (job_id, file_path, captured_at),
    )
    return cursor.lastrowid


def test_wall_lists_every_job_sorted_by_name_with_latest_capture(isolated_db):
    with get_db() as conn:
        _insert_job(conn, 1, "Zeta Camera", "zeta-camera")
        _insert_job(conn, 2, "alpha camera", "alpha-camera")
        _insert_job(conn, 3, "Middle Camera", "middle-camera")

        old_z = _insert_capture(conn, 1, "z/old.jpg", "2026-01-01T10:00:00+00:00")
        new_z = _insert_capture(conn, 1, "z/new.jpg", "2026-01-01T11:00:00+00:00")
        old_a = _insert_capture(conn, 2, "a/old.jpg", "2026-01-01T09:00:00+00:00")
        new_a = _insert_capture(conn, 2, "a/new.jpg", "2026-01-01T12:00:00+00:00")
        # Same timestamp as the previous capture: the higher id still wins.
        tie_a = _insert_capture(conn, 2, "a/tie.jpg", "2026-01-01T12:00:00+00:00")

    jobs = asyncio.run(list_wall_jobs())

    assert [job.name for job in jobs] == ["alpha camera", "Middle Camera", "Zeta Camera"]

    by_name = {job.name: job for job in jobs}
    assert by_name["alpha camera"].capture_id == tie_a
    assert by_name["alpha camera"].captured_at == "2026-01-01T12:00:00+00:00"
    assert by_name["alpha camera"].slug == "alpha-camera"
    assert by_name["Zeta Camera"].capture_id == new_z
    assert by_name["Middle Camera"].capture_id is None
    assert by_name["Middle Camera"].captured_at is None

    # Sanity: the older captures exist but are never reported as the latest.
    assert old_z != new_z and old_a != new_a and tie_a != new_a


def test_wall_is_a_reserved_spa_route():
    assert "wall" in RESERVED_SLUGS
