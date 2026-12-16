"""
Unit tests for snapshot retention and daily time-of-day auto-builds.

Retention: snapshots older than a job's `retention_days` window must be deleted
(file + thumbnail + DB row) exactly once per sweep, favourites must survive, and
the job's cached capture_count/storage_size must stay accurate.

Time-of-day auto-build: a job with `auto_build_time` set must become due once the
configured wall-clock time passes, and must not build twice on the same local day.
"""
import os
from datetime import timedelta

from backend.database import get_db
from backend.services import retention
from backend.services.auto_builder import _is_auto_build_due, get_next_auto_build_at
from backend.services.retention import (
    check_retention, count_expired_captures, get_next_retention_cleanup_at,
    get_retention_cutoff, purge_expired_captures, _run_sweep,
)
from backend.utils import get_now, to_iso
from conftest import insert_job


def _insert_capture(conn, job_id, captured_at, file_path, size=100, is_favorite=0):
    """Insert a capture row and create the backing file on disk."""
    cursor = conn.cursor()
    cursor.execute(
        """INSERT INTO captures (job_id, file_path, file_size, captured_at, is_favorite)
           VALUES (?, ?, ?, ?, ?)""",
        (job_id, file_path, size, captured_at, is_favorite)
    )
    conn.commit()
    return cursor.lastrowid


def _make_capture_file(captures_base, job_id, name):
    job_dir = os.path.join(captures_base, f"{job_id}_myjob")
    os.makedirs(job_dir, exist_ok=True)
    path = os.path.join(job_dir, name)
    with open(path, "w") as f:
        f.write("x" * 10)
    return os.path.relpath(path, captures_base)


# --------------------------------------------------------------------------
# Retention
# --------------------------------------------------------------------------

def test_retention_disabled_by_default(isolated_db):
    with get_db() as conn:
        job_id = insert_job(conn, capture_path="1_myjob")
        cursor = conn.cursor()
        cursor.execute("SELECT retention_days FROM jobs WHERE id = ?", (job_id,))
        job = dict(cursor.fetchone())

    assert job["retention_days"] == 0
    assert get_retention_cutoff(job) is None
    assert get_next_retention_cleanup_at(job) is None


def test_purge_deletes_only_expired_snapshots(isolated_db, captures_base):
    now = get_now()
    with get_db() as conn:
        job_id = insert_job(conn, capture_path="1_myjob")
        cursor = conn.cursor()
        cursor.execute("UPDATE jobs SET retention_days = 3 WHERE id = ?", (job_id,))

        old_rel = _make_capture_file(captures_base, job_id, "old.jpg")
        fresh_rel = _make_capture_file(captures_base, job_id, "fresh.jpg")
        _insert_capture(conn, job_id, to_iso(now - timedelta(days=10)), old_rel)
        _insert_capture(conn, job_id, to_iso(now - timedelta(hours=2)), fresh_rel)

        job = dict(cursor.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    assert count_expired_captures(job_id, get_retention_cutoff(job, now)) == 1

    result = purge_expired_captures(job, now)

    assert result["deleted"] == 1
    assert result["bytes_freed"] == 100

    with get_db() as conn:
        cursor = conn.cursor()
        rows = cursor.execute("SELECT file_path FROM captures WHERE job_id = ?", (job_id,)).fetchall()
        assert [r["file_path"] for r in rows] == [fresh_rel]

    assert not os.path.exists(os.path.join(captures_base, old_rel))
    assert os.path.exists(os.path.join(captures_base, fresh_rel))


def test_purge_keeps_the_full_three_day_window_after_a_midnight_build(isolated_db, captures_base):
    """Regression: a completed nightly build must not turn 3-day retention into
    "delete everything older than the last build" (which wiped snapshots past
    the configured window)."""
    now = get_now().replace(hour=12, minute=0, second=0, microsecond=0)
    midnight = now.replace(hour=0)
    with get_db() as conn:
        job_id = insert_job(conn, capture_path="1_myjob")
        cursor = conn.cursor()
        cursor.execute(
            """UPDATE jobs
               SET retention_days = 3, auto_build_enabled = 1, last_auto_build_at = ?
               WHERE id = ?""",
            (to_iso(midnight), job_id)
        )

        expired_rel = _make_capture_file(captures_base, job_id, "day4.jpg")
        in_window_rels = []
        for index, age in enumerate((timedelta(days=2, hours=12),
                                     timedelta(days=1, hours=12),
                                     timedelta(hours=2))):
            rel = _make_capture_file(captures_base, job_id, f"kept{index}.jpg")
            _insert_capture(conn, job_id, to_iso(now - age), rel)
            in_window_rels.append(rel)
        _insert_capture(conn, job_id, to_iso(now - timedelta(days=4)), expired_rel)

        job = dict(cursor.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    # The cutoff is the raw 3-day boundary, not the last build (today 00:00).
    assert get_retention_cutoff(job, now) == to_iso(now - timedelta(days=3))

    result = purge_expired_captures(job, now)

    assert result["deleted"] == 1
    with get_db() as conn:
        cursor = conn.cursor()
        rows = cursor.execute(
            "SELECT file_path FROM captures WHERE job_id = ?", (job_id,)
        ).fetchall()
    assert {r["file_path"] for r in rows} == set(in_window_rels)


def test_purge_keeps_favorite_snapshots(isolated_db, captures_base):
    now = get_now()
    with get_db() as conn:
        job_id = insert_job(conn, capture_path="1_myjob")
        cursor = conn.cursor()
        cursor.execute("UPDATE jobs SET retention_days = 1 WHERE id = ?", (job_id,))

        fav_rel = _make_capture_file(captures_base, job_id, "fav.jpg")
        exp_rel = _make_capture_file(captures_base, job_id, "exp.jpg")
        _insert_capture(conn, job_id, to_iso(now - timedelta(days=5)), fav_rel, is_favorite=1)
        _insert_capture(conn, job_id, to_iso(now - timedelta(days=5)), exp_rel)

        job = dict(cursor.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    result = purge_expired_captures(job, now)

    assert result["deleted"] == 1
    with get_db() as conn:
        cursor = conn.cursor()
        rows = cursor.execute("SELECT file_path FROM captures WHERE job_id = ?", (job_id,)).fetchall()
        assert [r["file_path"] for r in rows] == [fav_rel]
    assert os.path.exists(os.path.join(captures_base, fav_rel))


def test_purge_recomputes_job_storage_stats(isolated_db, captures_base):
    now = get_now()
    with get_db() as conn:
        job_id = insert_job(conn, capture_path="1_myjob")
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE jobs SET retention_days = 2, capture_count = 3, storage_size = 300 WHERE id = ?",
            (job_id,)
        )
        old_rel = _make_capture_file(captures_base, job_id, "a.jpg")
        keep_rel = _make_capture_file(captures_base, job_id, "b.jpg")
        _insert_capture(conn, job_id, to_iso(now - timedelta(days=9)), old_rel, size=100)
        _insert_capture(conn, job_id, to_iso(now - timedelta(days=9)), old_rel + "2", size=100)
        _insert_capture(conn, job_id, to_iso(now - timedelta(hours=1)), keep_rel, size=50)

        job = dict(cursor.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    purge_expired_captures(job, now)

    with get_db() as conn:
        cursor = conn.cursor()
        row = cursor.execute(
            "SELECT capture_count, storage_size FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        assert row["capture_count"] == 1
        assert row["storage_size"] == 50


def test_purge_skips_job_with_build_in_progress(isolated_db, captures_base):
    now = get_now()
    with get_db() as conn:
        job_id = insert_job(conn, capture_path="1_myjob")
        cursor = conn.cursor()
        cursor.execute("UPDATE jobs SET retention_days = 1 WHERE id = ?", (job_id,))
        rel = _make_capture_file(captures_base, job_id, "a.jpg")
        _insert_capture(conn, job_id, to_iso(now - timedelta(days=5)), rel)
        cursor.execute(
            """INSERT INTO processed_videos (job_id, job_name, name, file_path, file_size,
                   resolution, framerate, quality, total_frames, duration_seconds, status, created_at)
               VALUES (?, 'myjob', 'v', '', 0, '1920x1080', 30, 'medium', 0, 0, 'processing', ?)""",
            (job_id, to_iso(now))
        )
        job = dict(cursor.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    result = purge_expired_captures(job, now)

    assert result["deleted"] == 0
    assert result["skipped"] is True
    with get_db() as conn:
        cursor = conn.cursor()
        assert cursor.execute("SELECT COUNT(*) FROM captures WHERE job_id = ?", (job_id,)).fetchone()[0] == 1


def test_purge_runs_during_auto_build_but_keeps_its_pending_frames(isolated_db, captures_base):
    """Retention must not be paused by the nightly auto-builds themselves.

    They start at midnight — exactly when the daily sweep is due — and the
    frames they render are protected by the cutoff. Skipping the sweep here
    would postpone freeing space until the builds finish."""
    now = get_now()
    last_build = now - timedelta(days=2)
    with get_db() as conn:
        job_id = insert_job(conn, capture_path="1_myjob")
        cursor = conn.cursor()
        cursor.execute(
            """UPDATE jobs
               SET retention_days = 1, auto_build_enabled = 1,
                   last_auto_build_at = ?, auto_build_in_progress = 1
               WHERE id = ?""",
            (to_iso(last_build), job_id)
        )
        # An auto-build is rendering right now.
        cursor.execute(
            """INSERT INTO processed_videos (job_id, job_name, name, file_path, file_size,
                   resolution, framerate, quality, total_frames, duration_seconds,
                   status, build_source, created_at)
               VALUES (?, 'myjob', 'v', '', 0, '1920x1080', 30, 'medium', 0, 0,
                       'processing', 'auto', ?)""",
            (job_id, to_iso(now))
        )

        expired_rel = _make_capture_file(captures_base, job_id, "expired.jpg")
        pending_rel = _make_capture_file(captures_base, job_id, "pending.jpg")
        _insert_capture(conn, job_id, to_iso(now - timedelta(days=4)), expired_rel)
        _insert_capture(conn, job_id, to_iso(now - timedelta(days=1, hours=12)), pending_rel)

        job = dict(cursor.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    result = purge_expired_captures(job, now)

    assert result["skipped"] is False
    assert result["deleted"] == 1
    with get_db() as conn:
        cursor = conn.cursor()
        rows = cursor.execute(
            "SELECT file_path FROM captures WHERE job_id = ?", (job_id,)
        ).fetchall()
    assert [r["file_path"] for r in rows] == [pending_rel]


def test_retention_cutoff_protects_pending_auto_build_frames():
    """A pending auto-build covers (last_auto_build_at, now] — retention must
    not move the cutoff forward to the last build (that would delete far more
    than the configured window). It may only move it backward, to protect a
    build whose window outlives the raw retention boundary."""
    now = get_now()
    # Last build 20h ago: the raw 24h window already protects everything since
    # then, so the cutoff stays at the raw boundary.
    recent_job = {
        "id": 1,
        "retention_days": 1,
        "auto_build_enabled": 1,
        "last_auto_build_at": to_iso(now - timedelta(hours=20)),
    }
    assert get_retention_cutoff(recent_job, now) == to_iso(now - timedelta(days=1))

    # Last build 3 days ago: frames captured since then are still pending, so
    # the cutoff must not advance past that build even though the raw 1-day
    # window has long passed.
    stale_job = dict(recent_job, last_auto_build_at=to_iso(now - timedelta(days=3)))
    assert get_retention_cutoff(stale_job, now) == to_iso(now - timedelta(days=3))

    # With auto-build disabled there is nothing pending, so the raw window applies
    job_off = dict(stale_job, auto_build_enabled=0)
    assert get_retention_cutoff(job_off, now) == to_iso(now - timedelta(days=1))


def test_purge_keeps_frames_a_pending_auto_build_still_needs(isolated_db, captures_base):
    now = get_now()
    # The last build was 3 days ago and the next one has not run yet, so the
    # pending window is (3 days ago, now]. A 1-day retention window must not
    # delete frames inside that window even though they are already older
    # than the retention window.
    last_build = now - timedelta(days=3)
    with get_db() as conn:
        job_id = insert_job(conn, capture_path="1_myjob")
        cursor = conn.cursor()
        cursor.execute(
            """UPDATE jobs
               SET retention_days = 1, auto_build_enabled = 1, last_auto_build_at = ?
               WHERE id = ?""",
            (to_iso(last_build), job_id)
        )

        # 5 days old: older than both windows -> deleted
        stale_rel = _make_capture_file(captures_base, job_id, "stale.jpg")
        # 2 days old: outside the raw 1-day window but still inside the
        # pending build's (last_auto_build_at, now] range -> kept
        pending_rel = _make_capture_file(captures_base, job_id, "pending.jpg")
        # 2 hours old: comfortably inside both windows -> kept
        fresh_rel = _make_capture_file(captures_base, job_id, "fresh.jpg")

        _insert_capture(conn, job_id, to_iso(now - timedelta(days=5)), stale_rel)
        _insert_capture(conn, job_id, to_iso(now - timedelta(days=2)), pending_rel)
        _insert_capture(conn, job_id, to_iso(now - timedelta(hours=2)), fresh_rel)

        job = dict(cursor.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    result = purge_expired_captures(job, now)

    assert result["deleted"] == 1
    with get_db() as conn:
        cursor = conn.cursor()
        rows = cursor.execute(
            "SELECT file_path FROM captures WHERE job_id = ? ORDER BY file_path", (job_id,)
        ).fetchall()
        kept = {r["file_path"] for r in rows}
        assert stale_rel not in kept
        assert pending_rel in kept, "frames inside the pending build window must survive"
        assert fresh_rel in kept


def test_run_sweep_only_prunes_jobs_with_retention_enabled(isolated_db, captures_base):
    now = get_now()
    with get_db() as conn:
        enabled_id = insert_job(conn, capture_path="1_myjob", name="enabled")
        disabled_id = insert_job(conn, capture_path="2_myjob", name="disabled")
        cursor = conn.cursor()
        cursor.execute("UPDATE jobs SET retention_days = 1 WHERE id = ?", (enabled_id,))

        rel = _make_capture_file(captures_base, enabled_id, "a.jpg")
        _insert_capture(conn, enabled_id, to_iso(now - timedelta(days=5)), rel)
        rel2 = _make_capture_file(captures_base, disabled_id, "b.jpg")
        _insert_capture(conn, disabled_id, to_iso(now - timedelta(days=5)), rel2)

    results = _run_sweep(now)

    assert len(results) == 1
    assert results[0]["job_id"] == enabled_id

    with get_db() as conn:
        cursor = conn.cursor()
        assert cursor.execute("SELECT COUNT(*) FROM captures WHERE job_id = ?", (enabled_id,)).fetchone()[0] == 0
        # Job without retention keeps its snapshots
        assert cursor.execute("SELECT COUNT(*) FROM captures WHERE job_id = ?", (disabled_id,)).fetchone()[0] == 1


def test_check_retention_throttles_to_one_sweep_per_day():
    """check_retention claims the day before spawning its thread, so repeated
    calls on the scheduler's 10s tick cannot stack up sweeps."""
    today = get_now().date()
    started = []
    original = retention._spawn_sweep_thread

    def fake_spawn(now):
        started.append(now)
        # Simulate the spawned sweep finishing right away: otherwise the
        # in-progress guard (correctly) blocks every later call and masks the
        # day-based throttle this test is actually about.
        retention._sweep_in_progress = False

    retention._spawn_sweep_thread = fake_spawn
    retention._last_sweep_date = None
    retention._sweep_in_progress = False
    try:
        check_retention()
        assert len(started) == 1, "first call should start a sweep"
        check_retention()
        assert len(started) == 1, "second call on the same day must be throttled"
        assert retention._last_sweep_date == today

        # A new day allows another sweep
        retention._last_sweep_date = today - timedelta(days=1)
        check_retention()
        assert len(started) == 2, "a new local day should allow another sweep"

        # An in-progress sweep blocks a re-trigger even with force=True
        retention._sweep_in_progress = True
        check_retention(force=True)
        assert len(started) == 2, "must not start a sweep while one is in progress"
    finally:
        retention._sweep_in_progress = False
        retention._last_sweep_date = None
        retention._spawn_sweep_thread = original


def test_sweep_retries_after_skipping_a_job_with_a_build_in_progress(isolated_db, captures_base, monkeypatch):
    """A sweep that had to skip a job must not wait until tomorrow: the very
    next midnight window is also when the daily builds run, so a single skip
    used to postpone cleanup (and the space it frees) by ~24 hours."""
    now = get_now()
    with get_db() as conn:
        job_id = insert_job(conn, capture_path="1_myjob")
        cursor = conn.cursor()
        cursor.execute("UPDATE jobs SET retention_days = 1 WHERE id = ?", (job_id,))
        rel = _make_capture_file(captures_base, job_id, "a.jpg")
        _insert_capture(conn, job_id, to_iso(now - timedelta(days=5)), rel)
        cursor.execute(
            """INSERT INTO processed_videos (job_id, job_name, name, file_path, file_size,
                   resolution, framerate, quality, total_frames, duration_seconds, status, created_at)
               VALUES (?, 'myjob', 'v', '', 0, '1920x1080', 30, 'medium', 0, 0, 'processing', ?)""",
            (job_id, to_iso(now))
        )

    original_spawn = retention._spawn_sweep_thread
    retention._last_sweep_date = None
    retention._sweep_in_progress = False
    retention._next_sweep_attempt = None
    try:
        assert _run_sweep(now) == []
        retry_at = retention._next_sweep_attempt
        assert retry_at is not None, "a skipped job must schedule a retry"
        assert retry_at > now

        started = []

        def fake_spawn(when):
            started.append(when)
            # Simulate the spawned sweep finishing immediately.
            retention._sweep_in_progress = False

        retention._spawn_sweep_thread = fake_spawn
        retention._last_sweep_date = now.date()

        # The daily throttle still applies until the retry moment arrives.
        monkeypatch.setattr(retention, "get_now", lambda: retry_at - timedelta(seconds=1))
        check_retention()
        assert started == [], "must not retry before the delay has passed"

        monkeypatch.setattr(retention, "get_now", lambda: retry_at + timedelta(seconds=1))
        check_retention()
        assert len(started) == 1, "the sweep must be retried once the delay has passed"
    finally:
        retention._sweep_in_progress = False
        retention._last_sweep_date = None
        retention._next_sweep_attempt = None
        retention._spawn_sweep_thread = original_spawn


def test_next_retention_cleanup_at(isolated_db, captures_base):
    now = get_now()
    with get_db() as conn:
        job_id = insert_job(conn, capture_path="1_myjob")
        cursor = conn.cursor()
        job = dict(cursor.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())
        assert get_next_retention_cleanup_at(job, now) is None

        cursor.execute("UPDATE jobs SET retention_days = 3 WHERE id = ?", (job_id,))
        job = dict(cursor.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

        # No captures yet -> nothing scheduled
        assert get_next_retention_cleanup_at(job, now) is None

        rel = _make_capture_file(captures_base, job_id, "a.jpg")
        captured = now - timedelta(hours=1)
        _insert_capture(conn, job_id, to_iso(captured), rel)

        # Newest snapshot is 1h old -> becomes eligible in 3 days minus 1h
        assert get_next_retention_cleanup_at(job, now) == to_iso(captured + timedelta(days=3))

        # Once it is actually expired, cleanup is due now
        assert get_next_retention_cleanup_at(job, now + timedelta(days=4)) == get_retention_cutoff(job, now + timedelta(days=4))


# --------------------------------------------------------------------------
# Daily time-of-day auto-build
# --------------------------------------------------------------------------

def _base_job(**overrides):
    job = {
        "id": 1,
        "name": "job",
        "auto_build_enabled": 1,
        "auto_build_interval_hours": 168,
        "auto_build_time": None,
        "last_auto_build_at": None,
    }
    job.update(overrides)
    return job


def test_interval_mode_unchanged_by_time_feature():
    now = get_now()
    job = _base_job(last_auto_build_at=to_iso(now - timedelta(hours=168)))
    assert _is_auto_build_due(job, now) is True
    assert _is_auto_build_due(_base_job(last_auto_build_at=to_iso(now - timedelta(hours=167))), now) is False


def test_daily_build_not_due_before_configured_time():
    now = get_now().replace(hour=10, minute=0, second=0, microsecond=0)
    after_build_time = now.replace(hour=23, minute=16)
    job = _base_job(
        auto_build_time="23:15",
        last_auto_build_at=to_iso(now - timedelta(days=1)),
    )
    assert _is_auto_build_due(job, now) is False
    # Once the wall-clock time passes it becomes due
    assert _is_auto_build_due(job, after_build_time) is True


def test_daily_build_fires_once_per_local_day():
    now = get_now().replace(hour=23, minute=30, second=0, microsecond=0)
    job = _base_job(
        auto_build_time="23:15",
        # Already built earlier today
        last_auto_build_at=to_iso(now.replace(hour=0, minute=5)),
    )
    assert _is_auto_build_due(job, now) is False


def test_daily_build_requires_previous_build_timestamp():
    """Auto-build is seeded on enable; without it there is no window to build."""
    now = get_now()
    job = _base_job(auto_build_time="23:15", last_auto_build_at=None)
    assert _is_auto_build_due(job, now) is False


def test_next_auto_build_at_daily_before_and_after_time():
    real_now = get_now()
    # A time-of-day a few hours out (may wrap past midnight)
    future = real_now + timedelta(hours=5)
    hhmm = f"{future.hour:02d}:{future.minute:02d}"
    yesterday = real_now - timedelta(days=1)

    # Last build was yesterday and today's slot is still pending -> today
    job = _base_job(auto_build_time=hhmm, last_auto_build_at=to_iso(yesterday))
    next_at = get_next_auto_build_at(job)
    assert next_at is not None
    assert next_at.startswith(real_now.strftime("%Y-%m-%d"))

    # Already built today -> tomorrow
    job_today = _base_job(auto_build_time=hhmm, last_auto_build_at=to_iso(real_now))
    next_tomorrow = get_next_auto_build_at(job_today)
    assert next_tomorrow.startswith((real_now + timedelta(days=1)).strftime("%Y-%m-%d"))


def test_next_auto_build_at_falls_back_to_interval_without_time():
    now = get_now()
    last = now - timedelta(hours=48)
    job = _base_job(last_auto_build_at=to_iso(last))
    assert get_next_auto_build_at(job) == to_iso(last + timedelta(hours=168))