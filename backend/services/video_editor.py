"""Lightweight editing of completed timelapses with ffmpeg.

Two operations are supported, both non-destructive by default (the result is a
new video record; the source timelapse(s) stay untouched unless the caller asks
for them to be deleted afterwards):

* **Trim / retime** one timelapse: keep the ``[start, end]`` range and play it
  at a different speed.
* **Merge** several timelapses into one, in the given order. Inputs may differ
  in resolution and framerate: every clip is fitted (letterboxed, never
  stretched) into the first clip's frame geometry and framerate before the
  concat filter joins them.

Videos are rendered in background worker threads with progress reporting and
the same ffmpeg stall watchdog used by regular builds. The active process is
registered with :mod:`video_processor` so the existing cancel endpoint can
abort an edit as well.
"""
import json
import logging
import math
import os
import re
import selectors
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from .. import config
from ..database import get_db
from ..helpers.file_helpers import (
    cleanup_empty_parents,
    delete_video_files,
    resolve_video_path,
)
from . import encoders as encoders_module
from .event_service import add_event

logger = logging.getLogger(__name__)

_TIME_RE = re.compile(r"time=(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")


def _fmt_number(value: float) -> str:
    """Compact decimal string for ffmpeg arguments (no trailing zeros)."""
    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _parse_rate(value: Any) -> Optional[float]:
    """Parse an ffprobe frame-rate string such as ``30000/1001``."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in ("N/A", "0/0"):
        return None
    try:
        if "/" in text:
            num, den = text.split("/", 1)
            numerator = float(num)
            denominator = float(den)
            if denominator == 0:
                return None
            rate = numerator / denominator
        else:
            rate = float(text)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(rate) or rate <= 0:
        return None
    return rate


def _parse_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _parse_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def probe_video(path: str) -> Optional[Dict[str, Any]]:
    """Return basic info about a video file via ffprobe (None if unreadable).

    Keys: ``duration`` (seconds), ``width``, ``height``, ``fps`` and ``frames``
    (the last two may be ``None`` when the container doesn't report them).
    """
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries",
        "stream=width,height,avg_frame_rate,r_frame_rate,nb_frames,duration",
        "-show_entries", "format=duration",
        "-of", "json",
        path,
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except Exception:
        return None
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout or "{}")
    except (TypeError, ValueError):
        return None
    streams = data.get("streams") or []
    if not streams:
        return None
    stream = streams[0]
    fmt = data.get("format") or {}
    width = _parse_int(stream.get("width"))
    height = _parse_int(stream.get("height"))
    if not width or not height:
        return None
    duration = _parse_float(fmt.get("duration")) or _parse_float(stream.get("duration"))
    fps = _parse_rate(stream.get("avg_frame_rate")) or _parse_rate(stream.get("r_frame_rate"))
    frames = _parse_int(stream.get("nb_frames"))
    if frames is None and duration and fps:
        frames = max(1, int(round(duration * fps)))
    return {
        "duration": duration,
        "width": width,
        "height": height,
        "fps": fps,
        "frames": frames,
    }


def build_edit_command(
    source_path: str,
    output_path: str,
    *,
    start_seconds: float,
    end_seconds: float,
    speed: float,
    encoder_id: str,
    quality: str,
    source_fps: Optional[float] = None,
) -> List[str]:
    """Build the ffmpeg command for a trim/speed edit of one video."""
    cmd = ["ffmpeg", "-loglevel", "info"]
    cmd += encoders_module.extra_input_args(encoder_id)
    if start_seconds and start_seconds > 0:
        cmd += ["-ss", _fmt_number(start_seconds)]
    cmd += ["-i", source_path]
    trimmed = end_seconds - start_seconds
    if trimmed > 0:
        cmd += ["-t", _fmt_number(trimmed)]

    filters = []
    if abs(speed - 1.0) > 1e-9:
        filters.append(f"setpts=(PTS-STARTPTS)/{_fmt_number(speed)}")
    video_filter = ",".join(filters) if filters else None
    video_filter = encoders_module.append_video_filters(encoder_id, video_filter)
    if video_filter:
        cmd += ["-vf", video_filter]

    if abs(speed - 1.0) > 1e-9:
        if source_fps and source_fps > 0:
            # Keep a constant frame rate matching the retimed stream so players
            # that assume CFR play back at exactly the requested speed.
            output_fps = source_fps * speed
            cmd += ["-r", _fmt_number(output_fps)]
        else:
            cmd += ["-fps_mode", "vfr"]

    cmd += encoders_module.codec_args(encoder_id, quality)
    if encoders_module.needs_pixel_format(encoder_id):
        cmd += ["-pix_fmt", "yuv420p"]
    # Timelapse videos carry no audio; strip any imported track cleanly.
    cmd += ["-an", "-y", output_path]
    return cmd


def build_merge_command(
    source_paths: List[str],
    output_path: str,
    *,
    width: int,
    height: int,
    framerate: float,
    encoder_id: str,
    quality: str,
) -> List[str]:
    """Build the ffmpeg command that joins several videos into one.

    Every input is scaled to fit inside ``width`` x ``height`` without
    stretching, padded with black to fill the frame and resampled to the target
    framerate (so clips with different sizes or FPS can be concatenated).
    """
    if not source_paths:
        raise ValueError("At least one source video is required")
    width = max(2, int(width) - (int(width) % 2))
    height = max(2, int(height) - (int(height) % 2))
    fps_text = _fmt_number(framerate)

    cmd = ["ffmpeg", "-loglevel", "info"]
    cmd += encoders_module.extra_input_args(encoder_id)
    for path in source_paths:
        cmd += ["-i", path]

    segments = []
    for index in range(len(source_paths)):
        segments.append(
            f"[{index}:v]setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"setsar=1,fps={fps_text},format=yuv420p[v{index}]"
        )
    joined_labels = "".join(f"[v{i}]" for i in range(len(source_paths)))
    filter_parts = segments + [
        f"{joined_labels}concat=n={len(source_paths)}:v=1:a=0[cat]"
    ]
    if encoder_id == "h264_vaapi":
        filter_parts.append("[cat]format=nv12,hwupload[outv]")
    else:
        filter_parts.append("[cat]null[outv]")

    cmd += ["-filter_complex", ";".join(filter_parts), "-map", "[outv]"]
    cmd += encoders_module.codec_args(encoder_id, quality)
    if encoders_module.needs_pixel_format(encoder_id):
        cmd += ["-pix_fmt", "yuv420p"]
    cmd += ["-an", "-y", output_path]
    return cmd


def _update_progress(video_id: int, progress: float) -> None:
    from .state_manager import update_video_state
    update_video_state(video_id, "processing", min(max(progress, 0.0), 99.0))


def _video_exists(video_id: int) -> bool:
    with get_db() as conn:
        return conn.execute(
            "SELECT 1 FROM processed_videos WHERE id = ?", (video_id,)
        ).fetchone() is not None


def _is_nonempty_file(path: str) -> bool:
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


def _remove_partial(path: Optional[str]) -> None:
    if not path:
        return
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError as exc:
        logger.warning(f"Could not remove partial edit output {path}: {exc}")
    try:
        from .import_service import get_timelapses_path
        cleanup_empty_parents(path, get_timelapses_path())
    except Exception:
        pass


def _tail_error(stderr_text: str) -> str:
    lines = [line.strip() for line in (stderr_text or "").splitlines() if line.strip()]
    if not lines:
        return "Unknown error"
    return " | ".join(lines[-3:])[:200]


def _run_ffmpeg(
    cmd: List[str],
    video_id: int,
    expected_duration: Optional[float],
) -> Tuple[int, bool, str]:
    """Run ffmpeg with the shared stall watchdog and progress updates."""
    from . import video_processor

    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
    )
    video_processor.register_active_process(video_id, process)

    stderr_lines: List[str] = []
    stalled = False
    last_progress = 0.0
    selector = selectors.DefaultSelector()
    selector.register(process.stderr, selectors.EVENT_READ)
    try:
        while True:
            if not selector.select(timeout=config.VIDEO_BUILD_STALL_TIMEOUT):
                stalled = True
                logger.error(
                    f"Video edit stalled (no ffmpeg output for "
                    f"{config.VIDEO_BUILD_STALL_TIMEOUT}s), killing: video_id={video_id}"
                )
                process.kill()
                break

            line = process.stderr.readline()
            if not line:
                break
            stderr_lines.append(line)
            if expected_duration and expected_duration > 0:
                matches = _TIME_RE.findall(line)
                if matches:
                    hours, minutes, seconds = matches[-1]
                    elapsed = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
                    pct = min(99.0, max(0.0, elapsed / expected_duration * 100.0))
                    if pct > last_progress + 0.5:
                        last_progress = pct
                        _update_progress(video_id, pct)
        process.wait()
    finally:
        selector.close()
        video_processor.unregister_active_process(video_id)

    return process.returncode, stalled, "".join(stderr_lines[-30:])


def _fail_video(video_id: int, message: str) -> None:
    if not _video_exists(video_id):
        return
    from .video_processor import _update_video_status
    _update_video_status(video_id, "failed", 0, message)


def _complete_video(
    video_id: int,
    output_path: str,
    *,
    kind: str,
    fallback_fps: Optional[float] = None,
    fallback_duration: Optional[float] = None,
) -> None:
    """Record the final metadata for an edited/merged video and add a thumbnail."""
    from .state_manager import update_video_state
    from .video_processor import generate_thumbnail

    file_size = os.path.getsize(output_path)
    info = probe_video(output_path) or {}
    duration = info.get("duration") or fallback_duration or 0.0
    fps = info.get("fps") or fallback_fps or 0.0
    framerate = max(1, int(round(fps))) if fps else 30
    total_frames = info.get("frames") or (
        max(1, int(round(duration * fps))) if duration and fps else 0
    )
    resolution = None
    if info.get("width") and info.get("height"):
        resolution = f"{info['width']}x{info['height']}"

    with get_db() as conn:
        row = conn.execute(
            "SELECT name, job_name, job_id FROM processed_videos WHERE id = ?",
            (video_id,),
        ).fetchone()
        if not row:
            return
        video_name, job_name, job_id = row["name"], row["job_name"], row["job_id"]
        updates = ["resolution = ?", "framerate = ?"]
        values = [resolution or "", framerate]
        if not resolution:
            updates = ["framerate = ?"]
            values = [framerate]
        conn.execute(
            f"UPDATE processed_videos SET {', '.join(updates)} WHERE id = ?",
            [*values, video_id],
        )

    update_video_state(
        video_id,
        "completed",
        progress=100,
        file_size=file_size,
        duration_seconds=duration,
        total_frames=total_frames,
    )
    generate_thumbnail(video_id, output_path)

    verb = "merged" if kind == "merge" else "edited"
    logger.info(
        f"Video '{video_name}' {verb} (ID: {video_id}) - "
        f"Duration: {duration:.2f}s, Size: {file_size / (1024 * 1024):.2f}MB"
    )
    add_event(f"Video '{video_name}' {verb}", "video", {"video_id": video_id})
    try:
        from .notifications import send_event
        send_event(
            "video_build_completed",
            job_name or video_name,
            job_id,
            detail=f"\u201c{video_name}\u201d",
        )
    except Exception as exc:
        logger.debug(f"Could not notify about completed edit: {exc}")


def _delete_source_video(source_id: int) -> None:
    """Remove a source timelapse's files and database row after a successful edit."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT name, file_path, thumbnail_path FROM processed_videos WHERE id = ?",
            (source_id,),
        ).fetchone()
    if not row:
        return
    name = row["name"]
    abs_file = resolve_video_path(row["file_path"])
    abs_thumb = resolve_video_path(row["thumbnail_path"]) if row["thumbnail_path"] else None
    delete_video_files(abs_file, abs_thumb)
    from .import_service import get_timelapses_path
    cleanup_empty_parents(abs_file, get_timelapses_path())
    with get_db() as conn:
        conn.execute("DELETE FROM processed_videos WHERE id = ?", (source_id,))
    add_event(
        f"Source video '{name}' deleted after editing",
        "video",
        {"video_id": source_id},
    )
    logger.info(f"Deleted source video '{name}' (ID: {source_id}) after editing")


def process_video_edit(
    video_id: int,
    source_video_id: int,
    source_path: str,
    output_path: str,
    start_seconds: float,
    end_seconds: float,
    speed: float,
    quality: str,
    encoder: Optional[str] = None,
    source_fps: Optional[float] = None,
    delete_source: bool = False,
) -> None:
    """Background worker: trim and/or retime one video into a new file."""
    completed = False
    try:
        logger.info(
            f"Starting edit for video_id={video_id} (source {source_video_id}): "
            f"range={start_seconds}-{end_seconds}s, speed={speed}x"
        )
        encoder_id = encoders_module.resolve(encoder)
        with get_db() as conn:
            if not conn.execute(
                "SELECT 1 FROM processed_videos WHERE id = ?", (video_id,)
            ).fetchone():
                return
            conn.execute(
                "UPDATE processed_videos SET encoder = ? WHERE id = ?",
                (encoder_id, video_id),
            )

        trimmed_duration = end_seconds - start_seconds
        expected_duration = trimmed_duration / speed if speed > 0 else trimmed_duration
        cmd = build_edit_command(
            source_path,
            output_path,
            start_seconds=start_seconds,
            end_seconds=end_seconds,
            speed=speed,
            encoder_id=encoder_id,
            quality=quality,
            source_fps=source_fps,
        )
        logger.info(f"Running ffmpeg command: {' '.join(cmd)}")
        returncode, stalled, stderr_text = _run_ffmpeg(cmd, video_id, expected_duration)

        if not _video_exists(video_id):
            # Cancelled via the regular cancel endpoint (record already removed).
            _remove_partial(output_path)
            logger.info(f"Video edit cancelled for video_id={video_id}")
            return
        if stalled:
            _remove_partial(output_path)
            _fail_video(
                video_id,
                f"FFMPEG build stalled (no output for over "
                f"{config.VIDEO_BUILD_STALL_TIMEOUT}s) and was terminated",
            )
            return
        if returncode in (-9, -15) and not _is_nonempty_file(output_path):
            _remove_partial(output_path)
            logger.info(f"Video edit cancelled for video_id={video_id}")
            return
        if returncode != 0 or not _is_nonempty_file(output_path):
            _remove_partial(output_path)
            _fail_video(video_id, f"FFMPEG error: {_tail_error(stderr_text)}")
            return

        fallback_fps = (source_fps * speed) if source_fps and source_fps > 0 else None
        _complete_video(
            video_id,
            output_path,
            kind="edit",
            fallback_fps=fallback_fps,
            fallback_duration=expected_duration,
        )
        completed = True
        if delete_source and source_video_id and source_video_id != video_id:
            try:
                _delete_source_video(source_video_id)
            except Exception as exc:
                logger.error(
                    f"Failed to delete source video {source_video_id} after editing: {exc}"
                )
    except Exception as exc:
        logger.error(f"Error editing video {video_id}: {exc}", exc_info=True)
        if not completed:
            _remove_partial(output_path)
            _fail_video(video_id, str(exc))


def process_video_merge(
    video_id: int,
    source_video_ids: List[int],
    source_paths: List[str],
    output_path: str,
    width: int,
    height: int,
    framerate: float,
    expected_duration: Optional[float],
    quality: str,
    encoder: Optional[str] = None,
    delete_sources: bool = False,
) -> None:
    """Background worker: concatenate several videos into a new file."""
    completed = False
    try:
        logger.info(
            f"Starting merge for video_id={video_id} from {len(source_paths)} source(s)"
        )
        encoder_id = encoders_module.resolve(encoder)
        with get_db() as conn:
            if not conn.execute(
                "SELECT 1 FROM processed_videos WHERE id = ?", (video_id,)
            ).fetchone():
                return
            conn.execute(
                "UPDATE processed_videos SET encoder = ? WHERE id = ?",
                (encoder_id, video_id),
            )

        cmd = build_merge_command(
            source_paths,
            output_path,
            width=width,
            height=height,
            framerate=framerate,
            encoder_id=encoder_id,
            quality=quality,
        )
        logger.info(f"Running ffmpeg command: {' '.join(cmd)}")
        returncode, stalled, stderr_text = _run_ffmpeg(cmd, video_id, expected_duration)

        if not _video_exists(video_id):
            _remove_partial(output_path)
            logger.info(f"Video merge cancelled for video_id={video_id}")
            return
        if stalled:
            _remove_partial(output_path)
            _fail_video(
                video_id,
                f"FFMPEG build stalled (no output for over "
                f"{config.VIDEO_BUILD_STALL_TIMEOUT}s) and was terminated",
            )
            return
        if returncode in (-9, -15) and not _is_nonempty_file(output_path):
            _remove_partial(output_path)
            logger.info(f"Video merge cancelled for video_id={video_id}")
            return
        if returncode != 0 or not _is_nonempty_file(output_path):
            _remove_partial(output_path)
            _fail_video(video_id, f"FFMPEG error: {_tail_error(stderr_text)}")
            return

        _complete_video(
            video_id,
            output_path,
            kind="merge",
            fallback_fps=framerate,
            fallback_duration=expected_duration,
        )
        completed = True
        if delete_sources:
            for source_id in source_video_ids:
                if source_id and source_id != video_id:
                    try:
                        _delete_source_video(source_id)
                    except Exception as exc:
                        logger.error(
                            f"Failed to delete merged source video {source_id}: {exc}"
                        )
    except Exception as exc:
        logger.error(f"Error merging videos into {video_id}: {exc}", exc_info=True)
        if not completed:
            _remove_partial(output_path)
            _fail_video(video_id, str(exc))
