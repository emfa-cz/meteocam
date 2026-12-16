"""Auto-build variants for the three text-overlay render targets.

- 'timelapse': one video, overlay burned in during the build
- 'snapshots': one video, rendered from the captures as-is
- 'both': two videos — clean, and from the overlay-baked twins
"""
import json
from datetime import datetime, timedelta

from backend.database import get_db
from backend.services import auto_builder
from backend.services.retention import get_retention_cutoff
from backend.utils import get_now, to_iso

from conftest import insert_job


def _setup_job(overlay_target, now):
    with get_db() as conn:
        job_id = insert_job(conn, capture_path="1_overlayjob")
        cursor = conn.cursor()
        overlay = {"enabled": True, "text": "x {job_name}"}
        if overlay_target is not None:
            overlay["target"] = overlay_target
        cursor.execute(
            """
            UPDATE jobs
            SET auto_build_enabled = 1, last_auto_build_at = ?, capture_count = 1,
                auto_build_text_overlay = ?,
                auto_build_fps = 30, auto_build_quality = 'medium'
            WHERE id = ?
            """,
            (to_iso(now - timedelta(hours=1)), json.dumps(overlay), job_id),
        )
        cursor.execute(
            "INSERT INTO captures (job_id, file_path, file_size, captured_at) VALUES (?, ?, 1, ?)",
            (job_id, "1_overlayjob/a.jpg", to_iso(now - timedelta(minutes=30))),
        )
        conn.commit()
        job = dict(cursor.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())
    return job


def _run_with_fake_processor(monkeypatch, job, now):
    """Run the auto-build with process_video replaced: records the calls and
    immediately marks each created video row as completed."""
    calls = []

    def fake_process(video_id, job_dict, resolution, framerate, quality,
                     start_capture_id, end_capture_id, start_time, end_time,
                     output_path, text_overlay=None, use_snapshot_overlays=False,
                     encoder=None, start_time_exclusive=False):
        calls.append({
            "video_id": video_id,
            "resolution": resolution,
            "text_overlay": text_overlay,
            "use_snapshot_overlays": use_snapshot_overlays,
            "encoder": encoder,
            "framerate": framerate,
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
    auto_builder._run_auto_build(job, now)
    return calls


def _video_rows(job_id):
    with get_db() as conn:
        cursor = conn.cursor()
        return [
            dict(row) for row in cursor.execute(
                "SELECT name, status FROM processed_videos WHERE job_id = ? ORDER BY id",
                (job_id,),
            ).fetchall()
        ]


def test_timelapse_target_burns_overlay_during_build(isolated_db, captures_base, videos_base, monkeypatch):
    now = get_now()
    job = _setup_job("timelapse", now)

    calls = _run_with_fake_processor(monkeypatch, job, now)

    assert len(calls) == 1
    assert calls[0]["resolution"] == "native"
    assert calls[0]["use_snapshot_overlays"] is False
    assert calls[0]["text_overlay"] is not None

    rows = _video_rows(job["id"])
    assert len(rows) == 1
    assert rows[0]["status"] == "completed"
    assert not rows[0]["name"].endswith("_overlay")


def test_snapshots_target_renders_captures_as_is(isolated_db, captures_base, videos_base, monkeypatch):
    now = get_now()
    job = _setup_job("snapshots", now)

    calls = _run_with_fake_processor(monkeypatch, job, now)

    assert len(calls) == 1
    # Nothing re-rendered: the capture files already contain the overlay.
    assert calls[0]["text_overlay"] is None
    assert calls[0]["use_snapshot_overlays"] is False

    rows = _video_rows(job["id"])
    assert len(rows) == 1
    assert rows[0]["status"] == "completed"


def test_both_target_creates_clean_and_overlay_videos(isolated_db, captures_base, videos_base, monkeypatch):
    now = get_now()
    job = _setup_job("both", now)

    calls = _run_with_fake_processor(monkeypatch, job, now)

    assert len(calls) == 2
    assert calls[0]["use_snapshot_overlays"] is False
    assert calls[1]["use_snapshot_overlays"] is True
    assert all(c["text_overlay"] is None for c in calls)
    assert all(c["resolution"] == "native" for c in calls)

    rows = _video_rows(job["id"])
    assert len(rows) == 2
    assert not rows[0]["name"].endswith("_overlay")
    assert rows[1]["name"].endswith("_overlay")
    assert all(r["status"] == "completed" for r in rows)


def test_target_seconds_computes_framerate(isolated_db, captures_base, videos_base, monkeypatch):
    now = get_now()
    job = _setup_job("timelapse", now)

    with get_db() as conn:
        # 39 extra frames + the setup frame = 40; 40 frames over a 10 s target = 4 fps
        for i in range(39):
            conn.execute(
                "INSERT INTO captures (job_id, file_path, file_size, captured_at) VALUES (?, ?, 1, ?)",
                (job["id"], f"1_overlayjob/x{i}.jpg", to_iso(now - timedelta(minutes=29 - i % 29))),
            )
        conn.execute(
            "UPDATE jobs SET auto_build_target_seconds = 10, auto_build_fps = 30 WHERE id = ?",
            (job["id"],),
        )
        conn.commit()
        job = dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job["id"],)).fetchone())

    calls = _run_with_fake_processor(monkeypatch, job, now)

    assert len(calls) == 1
    assert calls[0]["framerate"] == 4
    assert calls[0]["encoder"] == "auto"


def test_daily_midnight_build_uses_previous_schedule_boundary_as_start(
    isolated_db, captures_base, videos_base, monkeypatch
):
    """A 24h job pinned to 12:00AM renders the previous calendar-day window
    (e.g. 9 Dec 00:00 -> 10 Dec 00:00), even if the scheduler runs a few
    seconds late, and retention keeps that pending window intact."""
    reference = get_now()
    midnight = datetime(
        reference.year, reference.month, reference.day, 0, 0, 0,
        tzinfo=reference.tzinfo,
    )
    now = midnight + timedelta(seconds=7)
    previous_midnight = midnight - timedelta(days=1)

    job = _setup_job("timelapse", now)
    with get_db() as conn:
        conn.execute(
            """UPDATE jobs
               SET auto_build_time = '00:00', auto_build_interval_hours = 24,
                   retention_days = 3, last_auto_build_at = ?
               WHERE id = ?""",
            (to_iso(previous_midnight + timedelta(seconds=5)), job["id"]),
        )
        conn.commit()
        job = dict(conn.execute(
            "SELECT * FROM jobs WHERE id = ?", (job["id"],)
        ).fetchone())

    calls = _run_with_fake_processor(monkeypatch, job, now)

    assert len(calls) == 1
    assert calls[0]["start_time"] == to_iso(previous_midnight)
    assert calls[0]["end_time"] == to_iso(midnight)
    assert calls[0]["start_time_exclusive"] is True

    with get_db() as conn:
        updated = dict(conn.execute(
            "SELECT * FROM jobs WHERE id = ?", (job["id"],)
        ).fetchone())

    # The next daily window starts exactly where this one ended. The pending
    # range is protected by clamping retention backward, never by moving the
    # cutoff forward to the last build.
    assert updated["last_auto_build_at"] == to_iso(midnight)
    assert get_retention_cutoff(updated, now) == to_iso(
        midnight + timedelta(seconds=7) - timedelta(days=3)
    )

    rows = _video_rows(job["id"])
    assert rows[0]["name"] == f"Test Job_auto_{previous_midnight:%Y%m%d}"


def test_auto_build_name_uses_capture_date_range_for_mixed_days(
    isolated_db, captures_base, videos_base, monkeypatch
):
    """Neither the render date nor the day with more frames wins: a build
    containing captures from multiple local days is named with their range."""
    now = get_now().replace(hour=12, minute=0, second=0, microsecond=0)
    first_day = now - timedelta(days=2)
    last_day = now - timedelta(days=1)

    job = _setup_job("timelapse", now)
    with get_db() as conn:
        conn.execute(
            "UPDATE jobs SET last_auto_build_at = ? WHERE id = ?",
            (to_iso(now - timedelta(days=3)), job["id"]),
        )
        conn.execute(
            "UPDATE captures SET captured_at = ? WHERE job_id = ?",
            (to_iso(first_day.replace(hour=10)), job["id"]),
        )
        conn.execute(
            "INSERT INTO captures (job_id, file_path, file_size, captured_at) VALUES (?, ?, 1, ?)",
            (job["id"], "1_overlayjob/b.jpg", to_iso(last_day.replace(hour=11))),
        )
        conn.commit()
        job = dict(conn.execute(
            "SELECT * FROM jobs WHERE id = ?", (job["id"],)
        ).fetchone())

    _run_with_fake_processor(monkeypatch, job, now)

    rows = _video_rows(job["id"])
    expected_dates = f"{first_day:%Y%m%d}-{last_day:%Y%m%d}"
    assert rows[0]["name"] == f"Test Job_auto_{expected_dates}"
