"""Serial auto-build queue and frozen capture windows.

Auto-builds must render one at a time, but waiting in the queue may not change
which snapshots a build renders: the window is fixed when the build becomes
due, not when the worker finally starts it.
"""
import os
import threading
import time
from datetime import datetime, timedelta

from backend.database import get_db
from backend.services import auto_builder, retention
from backend.utils import get_now, to_iso

from conftest import insert_job


def _insert_job(name, capture_path):
    with get_db() as conn:
        job_id = insert_job(conn, name=name, capture_path=capture_path)
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return dict(row)


def _due_daily_job(name, capture_path, last_build):
    job = _insert_job(name, capture_path)
    with get_db() as conn:
        conn.execute(
            """UPDATE jobs
               SET auto_build_enabled = 1, auto_build_time = '00:00',
                   auto_build_interval_hours = 24, last_auto_build_at = ?,
                   capture_count = 1
               WHERE id = ?""",
            (to_iso(last_build), job["id"]),
        )
        return dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job["id"],)).fetchone())


def _fake_processor(monkeypatch, calls):
    def fake_process(video_id, job_dict, resolution, framerate, quality,
                     start_capture_id, end_capture_id, start_time, end_time,
                     output_path, text_overlay=None, use_snapshot_overlays=False,
                     encoder=None, start_time_exclusive=False):
        calls.append({
            "video_id": video_id,
            "start_time": start_time,
            "end_time": end_time,
            "start_time_exclusive": start_time_exclusive,
        })
        with get_db() as conn:
            conn.execute(
                "UPDATE processed_videos SET status = 'completed' WHERE id = ?",
                (video_id,),
            )

    monkeypatch.setattr(auto_builder, "process_video", fake_process)


def test_explicit_window_keeps_snapshots_when_render_is_delayed(
    isolated_db, captures_base, videos_base, monkeypatch
):
    """The worker passes the due-time window even if the render starts a day
    later: captures after the boundary stay out of this build and the next
    window starts exactly at the boundary."""
    reference = get_now()
    midnight = datetime(
        reference.year, reference.month, reference.day, 0, 0, 0,
        tzinfo=reference.tzinfo,
    )
    previous_midnight = midnight - timedelta(days=1)

    job = _due_daily_job(
        "Delayed Job", "1_delayedjob", previous_midnight + timedelta(seconds=5)
    )

    with get_db() as conn:
        # Inside the frozen window: this build's snapshot.
        conn.execute(
            "INSERT INTO captures (job_id, file_path, file_size, captured_at) VALUES (?, ?, 1, ?)",
            (job["id"], "1_delayedjob/inside.jpg", to_iso(previous_midnight + timedelta(hours=12))),
        )
        # After the frozen window: must belong to the next build, even though
        # it is older than the moment the delayed render actually starts.
        conn.execute(
            "INSERT INTO captures (job_id, file_path, file_size, captured_at) VALUES (?, ?, 1, ?)",
            (job["id"], "1_delayedjob/next.jpg", to_iso(midnight + timedelta(hours=12))),
        )
        conn.commit()

    calls = []
    _fake_processor(monkeypatch, calls)

    delayed_now = midnight + timedelta(days=1, hours=3)
    frozen_window = (to_iso(previous_midnight), to_iso(midnight))
    auto_builder._run_auto_build(job, delayed_now, window=frozen_window)

    assert len(calls) == 1
    assert calls[0]["start_time"] == frozen_window[0]
    assert calls[0]["end_time"] == frozen_window[1]
    assert calls[0]["start_time_exclusive"] is True

    with get_db() as conn:
        updated = dict(conn.execute(
            "SELECT last_auto_build_at FROM jobs WHERE id = ?", (job["id"],)
        ).fetchone())
        video = dict(conn.execute(
            "SELECT name FROM processed_videos WHERE job_id = ?", (job["id"],)
        ).fetchone())

    # The next daily window must start at the frozen boundary, not a day later.
    assert updated["last_auto_build_at"] == frozen_window[1]
    # Only the in-window capture determines the name/date of this build.
    assert video["name"] == f"Delayed Job_auto_{previous_midnight:%Y%m%d}"


def test_check_auto_builds_renders_sequentially_with_frozen_windows(
    isolated_db, captures_base, videos_base, monkeypatch
):
    reference = get_now()
    midnight = datetime(
        reference.year, reference.month, reference.day, 0, 0, 0,
        tzinfo=reference.tzinfo,
    )
    now = midnight + timedelta(seconds=7)
    previous_midnight = midnight - timedelta(days=1)

    jobs = [
        _due_daily_job("First Job", "1_first", previous_midnight + timedelta(seconds=5)),
        _due_daily_job("Second Job", "2_second", previous_midnight + timedelta(seconds=5)),
    ]
    monkeypatch.setattr(auto_builder, "get_now", lambda: now)

    lock = threading.Lock()
    state = {"active": 0, "max_active": 0, "windows": []}

    def fake_run(job, when, window=None):
        with lock:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            state["windows"].append((job["id"], when, window))
        time.sleep(0.1)
        with get_db() as conn:
            conn.execute(
                "UPDATE jobs SET auto_build_in_progress = 0 WHERE id = ?",
                (job["id"],),
            )
        with lock:
            state["active"] -= 1

    monkeypatch.setattr(auto_builder, "_run_auto_build", fake_run)

    auto_builder.check_auto_builds()
    auto_builder._build_queue.join()

    assert state["max_active"] == 1
    assert {entry[0] for entry in state["windows"]} == {job["id"] for job in jobs}
    expected_window = (to_iso(previous_midnight), to_iso(midnight))
    for _job_id, when, window in state["windows"]:
        assert when == now
        assert window == expected_window


def test_queued_build_frames_survive_retention(isolated_db, captures_base):
    """A snapshot the queued build still needs must not be pruned while the
    build waits behind another render — even if it is past the raw retention
    window by the time the daily sweep runs."""
    now = get_now()
    job = _insert_job("Queued Job", "1_queuedjob")
    relative_path = "1_queuedjob/pending.jpg"
    absolute_path = os.path.join(captures_base, relative_path)
    os.makedirs(os.path.dirname(absolute_path), exist_ok=True)
    with open(absolute_path, "wb") as handle:
        handle.write(b"frame")

    with get_db() as conn:
        conn.execute(
            """UPDATE jobs
               SET retention_days = 1, auto_build_enabled = 1,
                   last_auto_build_at = ?, auto_build_in_progress = 1
               WHERE id = ?""",
            (to_iso(now - timedelta(days=2)), job["id"]),
        )
        # Inside the pending (last build, now] range, but older than the
        # 1-day retention window.
        conn.execute(
            "INSERT INTO captures (job_id, file_path, file_size, captured_at) VALUES (?, ?, 1, ?)",
            (job["id"], relative_path, to_iso(now - timedelta(hours=30))),
        )
        conn.commit()
        job = dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job["id"],)).fetchone())

    result = retention.purge_expired_captures(job, now)

    assert result["deleted"] == 0
    # The auto-build no longer pauses the sweep; the frozen frame must be
    # protected by the cutoff itself.
    assert result["skipped"] is False
    with get_db() as conn:
        remaining = conn.execute(
            "SELECT COUNT(*) FROM captures WHERE job_id = ?", (job["id"],)
        ).fetchone()[0]
    assert remaining == 1
