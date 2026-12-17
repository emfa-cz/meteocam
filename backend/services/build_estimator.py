"""
Build time estimation — predicts how long a timelapse video build will take.

The estimate combines a cost model (frame count, native resolution, encoder,
quality and per-frame text-overlay rendering) with calibration against recent
completed builds stored in ``processed_videos`` (wall-clock time from
``created_at`` to ``completed_at``). That way the same dialog shows a sensible
default on a fresh install and adapts to the actual machine once a few builds
have finished.
"""
import json
import logging
import os
from statistics import median
from typing import Any, Dict, Optional, Tuple

from ..utils import parse_iso
from . import encoders as encoders_module
from .text_overlay import config_is_active, job_overlay_config, overlay_target

logger = logging.getLogger(__name__)

REFERENCE_PIXELS = 1920 * 1080
DEFAULT_WIDTH = 1920
DEFAULT_HEIGHT = 1080
MIN_RESOLUTION_FACTOR = 0.2
MAX_RESOLUTION_FACTOR = 8.0

# Reference throughput on a mid-range CPU at 1080p: libx264 preset medium
# encodes ~12.5 fps, and preparing an overlay frame with Pillow runs at ~20 fps.
_SOFTWARE_ENCODE_SECONDS_PER_FRAME = 0.08
_OVERLAY_SECONDS_PER_FRAME = 0.05

# Relative cost of one encoded frame versus software x264.
_ENCODER_FACTORS = {
    "libx264": 1.0,
    "h264_nvenc": 0.12,
    "h264_qsv": 0.16,
    "h264_vaapi": 0.20,
    "h264_v4l2m2m": 0.70,
}
# Encoding cost multiplier per quality preset (preset stays 'medium'; only the
# rate-control target changes, so the effect is small).
_QUALITY_FACTORS = {
    "low": 0.90,
    "medium": 0.95,
    "high": 1.0,
    "maximum": 1.15,
}

_MAX_CALIBRATION_SAMPLES = 30
_MIN_CALIBRATION_ELAPSED = 1.0
_MAX_CALIBRATION_ELAPSED = 24 * 3600.0
_MIN_CALIBRATION_FRAMES = 5
_MIN_SPEED_RATIO = 0.1
_MAX_SPEED_RATIO = 10.0


def _parse_resolution(resolution: Optional[str]) -> Optional[Tuple[int, int]]:
    if not resolution or 'x' not in str(resolution):
        return None
    try:
        width, height = str(resolution).lower().split('x', 1)
        width, height = int(width), int(height)
    except (ValueError, TypeError):
        return None
    if width <= 0 or height <= 0:
        return None
    return width, height


def _range_filter(job_id: int, start_capture_id: Optional[int],
                  end_capture_id: Optional[int], start_time: Optional[str],
                  end_time: Optional[str]) -> Tuple[str, list]:
    """WHERE clause matching the capture selection in process_video()."""
    clause = "job_id = ?"
    params = [job_id]
    if start_time:
        clause += " AND captured_at >= ?"
        params.append(start_time)
    elif start_capture_id:
        clause += " AND id >= ?"
        params.append(start_capture_id)
    if end_time:
        clause += " AND captured_at <= ?"
        params.append(end_time)
    elif end_capture_id:
        clause += " AND id <= ?"
        params.append(end_capture_id)
    return clause, params


def _frames_in_range(conn, job_id: int, start_capture_id: Optional[int],
                     end_capture_id: Optional[int], start_time: Optional[str],
                     end_time: Optional[str]) -> int:
    clause, params = _range_filter(
        job_id, start_capture_id, end_capture_id, start_time, end_time
    )
    row = conn.execute(
        f"SELECT COUNT(*) FROM captures WHERE {clause}", params
    ).fetchone()
    return int(row[0] or 0) if row else 0


def _probe_frame_dimensions(conn, job_id: int, start_capture_id: Optional[int],
                            end_capture_id: Optional[int],
                            start_time: Optional[str],
                            end_time: Optional[str]) -> Tuple[int, int]:
    """Dimensions of a capture in the build range (native output size).

    Reads only the image header via Pillow and falls back to 1080p when no
    file can be opened (e.g. captures not present on this machine).
    """
    from PIL import Image
    from ..helpers.file_helpers import resolve_capture_path

    clause, params = _range_filter(
        job_id, start_capture_id, end_capture_id, start_time, end_time
    )
    # Try a few of the newest captures: the very newest file may be missing
    # (e.g. moved by an external cleanup), and older ones share its size.
    rows = conn.execute(
        f"SELECT file_path FROM captures WHERE {clause} "
        "AND file_path IS NOT NULL AND file_path != '' "
        "ORDER BY captured_at DESC LIMIT 20",
        params,
    ).fetchall()
    if len(rows) < 20:
        rows = list(rows) + conn.execute(
            "SELECT file_path FROM captures WHERE job_id = ? "
            "AND file_path IS NOT NULL AND file_path != '' "
            "ORDER BY captured_at DESC LIMIT 20",
            (job_id,),
        ).fetchall()

    for row in rows:
        try:
            path = resolve_capture_path(row[0])
            if not os.path.isfile(path):
                continue
            with Image.open(path) as img:
                if img.width > 0 and img.height > 0:
                    return int(img.width), int(img.height)
        except Exception as e:
            logger.debug(f"Could not probe capture resolution: {e}")

    return DEFAULT_WIDTH, DEFAULT_HEIGHT


def _variant_baseline_seconds(frames: int, width: int, height: int,
                              encoder: str, quality: str,
                              burn_overlay: bool) -> float:
    """Reference-machine seconds for one output variant."""
    resolution_factor = (width * height) / REFERENCE_PIXELS
    resolution_factor = max(MIN_RESOLUTION_FACTOR,
                            min(MAX_RESOLUTION_FACTOR, resolution_factor))

    encoder_factor = _ENCODER_FACTORS.get(encoder, 1.0)
    encoder_factor *= _QUALITY_FACTORS.get(quality, 1.0)

    per_frame = resolution_factor * (
        _SOFTWARE_ENCODE_SECONDS_PER_FRAME * encoder_factor
        + (_OVERLAY_SECONDS_PER_FRAME if burn_overlay else 0.0)
    )
    return frames * per_frame


def _row_burned_overlay(raw: Any) -> bool:
    if not raw:
        return False
    try:
        cfg = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return False
    return config_is_active(cfg)


def _history_speed_ratio(conn) -> Tuple[float, int]:
    """How much faster/slower this machine is than the reference model.

    Each recent completed build gives ``baseline_seconds / actual_seconds``;
    the median ignores occasional noisy runs (concurrent captures, a paused
    container, a build interrupted by a restart). Returns (ratio, samples).
    A ratio > 1 means faster than the reference.
    """
    rows = conn.execute(
        """
        SELECT total_frames, resolution, quality, encoder, text_overlay,
               created_at, completed_at
        FROM processed_videos
        WHERE status = 'completed'
          AND total_frames > 0
          AND created_at IS NOT NULL
          AND completed_at IS NOT NULL
        ORDER BY id DESC
        LIMIT ?
        """,
        (_MAX_CALIBRATION_SAMPLES,),
    ).fetchall()

    ratios = []
    for row in rows:
        data = dict(row)
        frames = int(data.get('total_frames') or 0)
        if frames < _MIN_CALIBRATION_FRAMES:
            continue
        dims = _parse_resolution(data.get('resolution'))
        if not dims:
            continue
        try:
            elapsed = (
                parse_iso(data['completed_at']) - parse_iso(data['created_at'])
            ).total_seconds()
        except (ValueError, TypeError):
            continue
        if elapsed < _MIN_CALIBRATION_ELAPSED or elapsed > _MAX_CALIBRATION_ELAPSED:
            continue

        baseline = _variant_baseline_seconds(
            frames,
            dims[0],
            dims[1],
            data.get('encoder') or encoders_module.SOFTWARE_ENCODER,
            data.get('quality') or 'medium',
            _row_burned_overlay(data.get('text_overlay')),
        )
        ratio = baseline / elapsed
        if _MIN_SPEED_RATIO <= ratio <= _MAX_SPEED_RATIO:
            ratios.append(ratio)

    if not ratios:
        return 1.0, 0
    return max(_MIN_SPEED_RATIO, min(_MAX_SPEED_RATIO, median(ratios))), len(ratios)


def estimate_build_time(
    conn,
    job: Dict[str, Any],
    *,
    start_capture_id: Optional[int] = None,
    end_capture_id: Optional[int] = None,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    quality: str = 'high',
    encoder: str = 'auto',
    text_overlay: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Estimate how long a manual video build for ``job`` will take.

    Mirrors the variant logic in ``POST /api/videos/``:
    - timelapse overlay target: one video, overlay burned in when active
    - snapshots target: one video, captures already contain the overlay
    - both target: two videos (clean + overlay-baked twins), neither burns the
      overlay during the build
    """
    frames = _frames_in_range(
        conn, job['id'], start_capture_id, end_capture_id, start_time, end_time
    )

    encoder_id = encoders_module.resolve(encoder)

    overlay_cfg = job_overlay_config(dict(job))
    target = overlay_target(overlay_cfg) if overlay_cfg else None
    if target == 'both':
        # Two encode-only variants from the clean captures and overlay twins.
        burn_variants = [False, False]
    elif target == 'snapshots':
        burn_variants = [False]
    else:
        requested = text_overlay if isinstance(text_overlay, dict) else None
        burn_variants = [config_is_active(requested)]

    if frames <= 0:
        return {
            "frames": 0,
            "variants": len(burn_variants),
            "estimated_seconds": 0.0,
            "resolution": f"{DEFAULT_WIDTH}x{DEFAULT_HEIGHT}",
            "encoder": encoder_id,
            "calibrated": False,
            "samples": 0,
        }

    width, height = _probe_frame_dimensions(
        conn, job['id'], start_capture_id, end_capture_id, start_time, end_time
    )
    baseline = sum(
        _variant_baseline_seconds(frames, width, height, encoder_id, quality, burn)
        for burn in burn_variants
    )
    speed_ratio, samples = _history_speed_ratio(conn)
    estimated = baseline / speed_ratio

    return {
        "frames": frames,
        "variants": len(burn_variants),
        "estimated_seconds": round(estimated, 2),
        "resolution": f"{width}x{height}",
        "encoder": encoder_id,
        "calibrated": samples > 0,
        "samples": samples,
    }
