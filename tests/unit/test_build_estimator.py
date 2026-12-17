"""Manual build time estimation.

Covers frame selection, cost-model scaling (resolution, overlay, encoder),
overlay render targets matching the real build variants, and calibration from
recent completed builds.
"""
import json
import os
from datetime import timedelta

import pytest
from PIL import Image

from backend.database import get_db
from backend.services import build_estimator, encoders
from backend.utils import get_now, to_iso

from conftest import insert_job


def _job(overlay_target=None, overlay_text="Frame {frame}"):
    with get_db() as conn:
        job_id = insert_job(conn, capture_path="1_Test Job")
        if overlay_target is not None:
            overlay = {"enabled": True, "target": overlay_target,
                       "texts": [{"text": overlay_text}]}
            conn.execute(
                "UPDATE jobs SET auto_build_text_overlay = ? WHERE id = ?",
                (json.dumps(overlay), job_id),
            )
            conn.commit()
        return dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())


def _add_captures(job_id, count, start=None):
    start = start or get_now()
    with get_db() as conn:
        for i in range(count):
            conn.execute(
                "INSERT INTO captures (job_id, file_path, file_size, captured_at) "
                "VALUES (?, ?, 1, ?)",
                (job_id, f"1_Test Job/frame_{i:04d}.jpg",
                 to_iso(start + timedelta(minutes=i))),
            )
        conn.commit()
    return start


def _estimate(job, **kwargs):
    with get_db() as conn:
        return build_estimator.estimate_build_time(conn, job, **kwargs)


def _use_software(monkeypatch):
    """Make encoder resolution deterministic without running ffmpeg probes."""
    monkeypatch.setattr(
        encoders, "is_supported",
        lambda name: (name == "libx264", "test"),
    )


def _insert_completed_build(*, frames, resolution="1920x1080", encoder="libx264",
                            quality="high", overlay=None, elapsed_seconds=10.0):
    now = get_now()
    with get_db() as conn:
        job_id = insert_job(conn, name="History", capture_path="2_History")
        conn.execute(
            """
            INSERT INTO processed_videos (
                job_id, job_name, name, file_path, file_size, resolution,
                framerate, quality, total_frames, duration_seconds, status,
                created_at, completed_at, text_overlay, encoder
            ) VALUES (?, 'History', 'old', 'old.mp4', 1, ?, 30, ?, ?, 0,
                      'completed', ?, ?, ?, ?)
            """,
            (
                job_id, resolution, quality, frames,
                to_iso(now - timedelta(seconds=elapsed_seconds)), to_iso(now),
                json.dumps(overlay) if overlay else None, encoder,
            ),
        )
        conn.commit()


def test_estimate_counts_only_captures_in_range(isolated_db, captures_base,
                                                videos_base, monkeypatch):
    _use_software(monkeypatch)
    job = _job()
    start = _add_captures(job["id"], 10)

    whole = _estimate(job)
    assert whole["frames"] == 10
    assert whole["variants"] == 1
    assert whole["calibrated"] is False
    assert whole["samples"] == 0
    # 10 frames at the 1080p software reference (0.08 s each).
    assert whole["estimated_seconds"] == 0.8
    assert whole["resolution"] == "1920x1080"

    # start_time/end_time use the same inclusive bounds as process_video().
    narrowed = _estimate(
        job,
        start_time=to_iso(start + timedelta(minutes=2)),
        end_time=to_iso(start + timedelta(minutes=5)),
    )
    assert narrowed["frames"] == 4
    assert narrowed["estimated_seconds"] == pytest.approx(0.32)

    assert _estimate(job, start_time=to_iso(start + timedelta(hours=1)))["frames"] == 0


def test_real_capture_resolution_scales_the_estimate(isolated_db, captures_base,
                                                     videos_base, monkeypatch):
    _use_software(monkeypatch)
    job = _job()
    start = _add_captures(job["id"], 3)
    absolute = os.path.join(captures_base, "1_Test Job", "frame_0000.jpg")
    os.makedirs(os.path.dirname(absolute), exist_ok=True)
    Image.new("RGB", (3840, 2160), (0, 0, 0)).save(absolute, format="JPEG")

    estimate = _estimate(job)

    assert estimate["resolution"] == "3840x2160"
    # 4K is 4x the reference pixel count.
    assert estimate["estimated_seconds"] == pytest.approx(3 * 0.08 * 4)
    del start


def test_overlay_and_encoder_change_the_estimate(isolated_db, captures_base,
                                                 videos_base, monkeypatch):
    _use_software(monkeypatch)
    job = _job()
    _add_captures(job["id"], 10)

    plain = _estimate(job, encoder="libx264")
    with_overlay = _estimate(
        job, encoder="libx264",
        text_overlay={"enabled": True, "texts": [{"text": "x"}]},
    )
    inactive_overlay = _estimate(
        job, encoder="libx264",
        text_overlay={"enabled": False, "texts": [{"text": "x"}]},
    )

    assert with_overlay["estimated_seconds"] > plain["estimated_seconds"]
    assert with_overlay["variants"] == 1
    assert inactive_overlay["estimated_seconds"] == plain["estimated_seconds"]

    # Hardware encoders are faster, especially without the per-frame overlay.
    monkeypatch.setattr(
        encoders, "is_supported",
        lambda name: (name in ("libx264", "h264_nvenc"), "test"),
    )
    nvenc = _estimate(job, encoder="h264_nvenc")
    nvenc_overlay = _estimate(
        job, encoder="h264_nvenc",
        text_overlay={"enabled": True, "texts": [{"text": "x"}]},
    )
    assert nvenc["encoder"] == "h264_nvenc"
    assert nvenc["estimated_seconds"] < plain["estimated_seconds"]
    # The Pillow overlay pass dominates a hardware encode.
    assert nvenc_overlay["estimated_seconds"] > nvenc["estimated_seconds"] * 2


def test_overlay_targets_mirror_manual_build_variants(isolated_db, captures_base,
                                                      videos_base, monkeypatch):
    _use_software(monkeypatch)
    active_overlay = {"enabled": True, "texts": [{"text": "x"}]}

    timelapse_job = _job("timelapse")
    snapshots_job = _job("snapshots")
    both_job = _job("both")
    for job in (timelapse_job, snapshots_job, both_job):
        _add_captures(job["id"], 10)

    timelapse = _estimate(timelapse_job, text_overlay=active_overlay)
    snapshots = _estimate(snapshots_job, text_overlay=active_overlay)
    both = _estimate(both_job, text_overlay=active_overlay)
    plain = _estimate(timelapse_job, text_overlay=None)

    # 'timelapse' burns the requested overlay into the one output video.
    assert timelapse["variants"] == 1
    assert timelapse["estimated_seconds"] > plain["estimated_seconds"]
    # 'snapshots' renders the already-overlaid captures as-is.
    assert snapshots["variants"] == 1
    assert snapshots["estimated_seconds"] == plain["estimated_seconds"]
    # 'both' produces two encode-only videos (clean + overlay-baked twins).
    assert both["variants"] == 2
    assert both["estimated_seconds"] == plain["estimated_seconds"] * 2


def test_calibration_follows_recent_completed_builds(isolated_db, captures_base,
                                                     videos_base, monkeypatch):
    _use_software(monkeypatch)
    job = _job()
    _add_captures(job["id"], 100)

    uncalibrated = _estimate(job)
    assert uncalibrated["estimated_seconds"] == 8.0
    assert uncalibrated["calibrated"] is False

    # History: 100 frames finished in 4 s on this server, while the reference
    # model expects 8 s -> twice as fast, so the estimate halves.
    _insert_completed_build(frames=100, elapsed_seconds=4.0)

    calibrated = _estimate(job)
    assert calibrated["calibrated"] is True
    assert calibrated["samples"] == 1
    assert calibrated["estimated_seconds"] == 4.0


def test_calibration_ignores_incomplete_and_tiny_builds(isolated_db, captures_base,
                                                        videos_base, monkeypatch):
    _use_software(monkeypatch)
    job = _job()
    _add_captures(job["id"], 100)

    # Failed/processing rows are not calibration data.
    now = get_now()
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO processed_videos (
                job_id, job_name, name, file_path, file_size, resolution,
                framerate, quality, total_frames, duration_seconds, status,
                created_at, completed_at
            ) VALUES (?, 'J', 'failed', 'f.mp4', 1, '1920x1080', 30, 'high',
                      100, 0, 'failed', ?, ?)
            """,
            (job["id"], to_iso(now - timedelta(seconds=1)), to_iso(now)),
        )
        conn.commit()
    # Tiny builds are dominated by startup overhead and are ignored.
    _insert_completed_build(frames=2, elapsed_seconds=1.0)

    estimate = _estimate(job)
    assert estimate["calibrated"] is False
    assert estimate["samples"] == 0
    assert estimate["estimated_seconds"] == 8.0


def test_overlay_history_calibration_uses_stored_overlay(isolated_db, captures_base,
                                                         videos_base, monkeypatch):
    _use_software(monkeypatch)
    job = _job()
    _add_captures(job["id"], 100)

    # An overlaid build takes longer, so its baseline includes overlay cost.
    # 100 frames with overlay baseline = 100 * (0.08 + 0.05) = 13 s; finished
    # in 6.5 s -> speed ratio 2.0 -> an unoverlaid 8 s build predicts 4 s.
    _insert_completed_build(
        frames=100, elapsed_seconds=6.5,
        overlay={"enabled": True, "texts": [{"text": "x"}]},
    )

    estimate = _estimate(job, text_overlay=None)
    assert estimate["calibrated"] is True
    assert estimate["estimated_seconds"] == 4.0
