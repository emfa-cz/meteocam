"""
Regression tests for: a job that silently stops capturing while the UI still
shows it as Active.

Root cause: the capture worker added the job id to `captures_in_progress`
before submitting the capture and removed it in an unprotected block at the
end of a `finally`. If anything in that cleanup raised (most likely a
"database is locked" while a build/cleanup held the SQLite write lock, or the
worker thread being killed), the id was never removed. Every later capture
for that job was then skipped forever: the job's schedule was still being
recalculated (so the API kept showing a fresh "Next Capture" and status
Active), but no snapshot was ever produced. Only a process restart cleared
the in-memory set — exactly the symptom reported in production.

Fixes covered here:
  1. The in-progress marker is always cleared, even if finalizing the
     schedule raises.
  2. A marker whose worker never finished is reclaimed automatically after a
     bounded time (no restart needed).
  3. Captures are submitted without blocking the scheduler loop, so one slow
     source can't delay/reap-block the others.
"""
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, "/app")

from backend import database  # noqa: E402
from backend.services import capture_scheduler as cs  # noqa: E402
from backend.utils import get_now  # noqa: E402

from conftest import insert_job  # noqa: E402


def _make_scheduler():
    scheduler = cs.CaptureScheduler()
    return scheduler


def _load_job(job_id):
    with database.get_db() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return database.dict_from_row(row)


def test_finalize_failure_still_clears_in_progress(isolated_db, monkeypatch):
    """An exception while writing the schedule back must not freeze the job."""
    with database.get_db() as conn:
        job_id = insert_job(conn)
    job = _load_job(job_id)
    now = get_now()

    scheduler = _make_scheduler()
    scheduler._mark_capture_started(job)
    assert job_id in scheduler.captures_in_progress

    monkeypatch.setattr(cs, "capture_image", lambda job: (True, None, True))

    def boom(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(cs, "calculate_job_state", boom)

    try:
        # Must not raise: finalization errors are logged, not propagated.
        scheduler._execute_single_capture(job, now)
    finally:
        scheduler.executor.shutdown(wait=True)

    assert job_id not in scheduler.captures_in_progress, (
        "a failed finalization left the job marked in progress forever"
    )


def test_stuck_marker_is_reclaimed_automatically(isolated_db, monkeypatch, tmp_path):
    """A marker older than the watchdog window is released without a restart."""
    from backend.services import event_service

    monkeypatch.setattr(event_service, "EVENTS_FILE", str(tmp_path / "events.json"))

    with database.get_db() as conn:
        job_id = insert_job(conn)
    job = _load_job(job_id)

    scheduler = _make_scheduler()
    try:
        stale_age = scheduler._capture_stuck_after_seconds() + 5
        scheduler.captures_in_progress[job_id] = (
            time.monotonic() - stale_age, job["name"]
        )

        assert scheduler.is_capture_in_progress(job_id) is False, (
            "a stuck marker must not block new captures"
        )

        scheduler._reclaim_stuck_captures()

        assert job_id not in scheduler.captures_in_progress
    finally:
        scheduler.executor.shutdown(wait=True)

    messages = [e["message"] for e in event_service.get_events()]
    assert any("Stuck capture" in m for m in messages), (
        "reclaiming a stuck capture should be recorded in the event log"
    )


def test_recent_capture_marker_is_not_reclaimed(isolated_db):
    """A capture that is genuinely still running must keep its marker."""
    with database.get_db() as conn:
        job_id = insert_job(conn)
    job = _load_job(job_id)

    scheduler = _make_scheduler()
    try:
        scheduler._mark_capture_started(job)
        scheduler._reclaim_stuck_captures()

        assert scheduler.is_capture_in_progress(job_id) is True
        assert job_id in scheduler.captures_in_progress
    finally:
        scheduler.executor.shutdown(wait=True)


def test_capture_submission_does_not_block_the_scheduler_loop(isolated_db, monkeypatch):
    """Submitting captures returns immediately, even when a capture is slow."""
    with database.get_db() as conn:
        job_id = insert_job(conn)
    job = _load_job(job_id)

    started = threading.Event()
    release = threading.Event()

    def slow_capture(job, capture_time):
        started.set()
        release.wait(timeout=10)

    scheduler = _make_scheduler()
    monkeypatch.setattr(scheduler, "_execute_single_capture", slow_capture)

    try:
        before = time.monotonic()
        scheduler._execute_captures_parallel([job], get_now())
        elapsed = time.monotonic() - before

        assert started.wait(timeout=5), "the capture task never started"
        assert elapsed < 1.0, (
            f"submitting a capture blocked the scheduler loop for {elapsed:.2f}s"
        )
    finally:
        release.set()
        scheduler.executor.shutdown(wait=True)
