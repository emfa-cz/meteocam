"""Video thumbnail generation service.

Timelapse thumbnails are WebP images picked from the most visually
interesting moment of the video.  A handful of low-resolution frames are
sampled across the whole timeline and scored by colourfulness, contrast,
brightness and how much they differ from their neighbours.  When analysis is
not possible (missing ffmpeg, unreadable video, ...) the middle of the video
is used instead, so thumbnail generation stays reliable.
"""
import io
import logging
import os
import subprocess
from typing import List, Optional

from PIL import Image, ImageChops, ImageStat

logger = logging.getLogger(__name__)

VIDEO_THUMBNAIL_SUFFIX = "_thumb.webp"
VIDEO_THUMBNAIL_QUALITY = 82
VIDEO_THUMBNAIL_MAX_WIDTH = 1280

# Low-resolution analysis frames (fixed 16:9 size keeps raw frame parsing
# trivial; distortion does not matter for scoring).
_SAMPLE_WIDTH = 96
_SAMPLE_HEIGHT = 54
_SAMPLE_FRAME_BYTES = _SAMPLE_WIDTH * _SAMPLE_HEIGHT * 3
_SAMPLE_COUNT = 20
_SAMPLE_TIMEOUT = 25
_FRAME_TIMEOUT = 30


def get_video_thumbnail_path(video_path: str) -> str:
    """Return the standard WebP thumbnail path for *video_path*."""
    return os.path.splitext(video_path)[0] + VIDEO_THUMBNAIL_SUFFIX


def thumbnail_media_type(path: Optional[str]) -> str:
    """MIME type for a thumbnail file (legacy JPEG or WebP)."""
    if path and path.lower().endswith(".webp"):
        return "image/webp"
    return "image/jpeg"


def _probe_duration(video_path: str) -> Optional[float]:
    """Video duration in seconds via ffprobe, or None when unavailable."""
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "csv=p=0",
                video_path,
            ],
            capture_output=True, text=True, timeout=15,
        )
        if result.returncode == 0 and result.stdout.strip():
            duration = float(result.stdout.strip())
            if duration > 0:
                return duration
    except Exception:
        pass
    return None


def _sample_frames(video_path: str, duration: float, count: int) -> List[Image.Image]:
    """Decode up to *count* small RGB frames spread across the video."""
    fps = count / duration
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin",
        "-i", video_path,
        "-an",
        "-vf", f"fps={fps:.6f},scale={_SAMPLE_WIDTH}:{_SAMPLE_HEIGHT}:flags=area",
        "-frames:v", str(count),
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "pipe:1",
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, timeout=_SAMPLE_TIMEOUT,
        )
    except Exception as e:
        logger.debug(f"Video thumbnail frame sampling failed for {video_path}: {e}")
        return []
    if result.returncode != 0:
        return []

    data = result.stdout
    frames: List[Image.Image] = []
    for offset in range(0, len(data) - _SAMPLE_FRAME_BYTES + 1, _SAMPLE_FRAME_BYTES):
        chunk = data[offset:offset + _SAMPLE_FRAME_BYTES]
        try:
            frames.append(
                Image.frombytes("RGB", (_SAMPLE_WIDTH, _SAMPLE_HEIGHT), chunk)
            )
        except Exception:
            break
    return frames


def _score_frames(frames: List[Image.Image]) -> List[float]:
    """Score sampled frames; higher means a more interesting moment."""
    if not frames:
        return []

    grays = [frame.convert("L") for frame in frames]
    scores: List[float] = []
    for index, frame in enumerate(frames):
        stat = ImageStat.Stat(frame)
        brightness = sum(stat.mean) / 3.0 / 255.0
        contrast = sum(stat.stddev) / 3.0 / 255.0
        saturation = ImageStat.Stat(frame.convert("HSV")).mean[1] / 255.0

        changes = []
        if index > 0:
            diff = ImageChops.difference(grays[index], grays[index - 1])
            changes.append(ImageStat.Stat(diff).mean[0] / 255.0)
        if index + 1 < len(frames):
            diff = ImageChops.difference(grays[index], grays[index + 1])
            changes.append(ImageStat.Stat(diff).mean[0] / 255.0)
        change = sum(changes) / len(changes) if changes else 0.0

        # Near-black frames make poor thumbnails: fade their score out.
        exposure = min(1.0, brightness / 0.22)
        score = (
            0.45 * saturation
            + 0.25 * contrast
            + 0.30 * change
        ) * (0.20 + 0.80 * exposure)
        scores.append(score)
    return scores


def choose_interesting_index(frames: List[Image.Image]) -> int:
    """Return the index of the most interesting sampled frame."""
    if not frames:
        return 0
    scores = _score_frames(frames)
    best = max(range(len(scores)), key=lambda i: scores[i])
    return best


def _extract_frame_png(video_path: str, timestamp: float) -> Optional[bytes]:
    """Extract one full-resolution frame as PNG bytes at *timestamp*."""
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin",
        "-ss", f"{max(0.0, timestamp):.3f}",
        "-i", video_path,
        "-frames:v", "1",
        "-f", "image2pipe",
        "-vcodec", "png",
        "pipe:1",
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, timeout=_FRAME_TIMEOUT,
        )
    except Exception as e:
        logger.debug(f"Video thumbnail frame extraction failed for {video_path}: {e}")
        return None
    if result.returncode != 0 or not result.stdout:
        return None
    return result.stdout


def _save_webp(image_bytes: bytes, thumb_path: str, max_width: int, quality: int) -> bool:
    """Convert PNG bytes to a resized WebP at *thumb_path* atomically."""
    tmp_path = f"{thumb_path}.tmp"
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            if max_width and img.width > max_width:
                ratio = max_width / float(img.width)
                new_size = (max_width, max(1, int(round(img.height * ratio))))
                img = img.resize(new_size, Image.Resampling.LANCZOS)
            os.makedirs(os.path.dirname(thumb_path) or ".", exist_ok=True)
            img.save(tmp_path, format="WEBP", quality=quality, method=6)
        os.replace(tmp_path, thumb_path)
        try:
            os.chmod(thumb_path, 0o644)
        except OSError:
            pass
        return True
    except Exception as e:
        logger.debug(f"Could not save video thumbnail {thumb_path}: {e}")
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        return False


def generate_thumbnail_file(
    video_path: str,
    thumb_path: str,
    *,
    max_width: int = VIDEO_THUMBNAIL_MAX_WIDTH,
    quality: int = VIDEO_THUMBNAIL_QUALITY,
    sample_count: int = _SAMPLE_COUNT,
) -> bool:
    """Pick the most interesting frame of *video_path* and save it as WebP."""
    if not os.path.isfile(video_path):
        logger.warning(f"Cannot generate thumbnail: video file not found at {video_path}")
        return False

    duration = _probe_duration(video_path)
    if duration is None:
        # Unknown duration: let ffmpeg grab a middle-ish fallback frame below.
        logger.debug(f"Could not probe duration for {video_path}; using fallback frame")

    chosen_timestamp: Optional[float] = None
    if duration and sample_count > 1:
        frames = _sample_frames(video_path, duration, sample_count)
        if frames:
            best_index = choose_interesting_index(frames)
            chosen_timestamp = (
                (best_index + 0.5) * duration / float(sample_count)
            )
            # Keep clear of the very end where the seek could miss a frame.
            chosen_timestamp = min(chosen_timestamp, max(0.0, duration - 0.05))

    fallback_timestamp = max(0.0, (duration or 0.0) / 2.0)
    candidates = []
    if chosen_timestamp is not None:
        candidates.append(chosen_timestamp)
    candidates.extend([fallback_timestamp, 0.0])

    tried = set()
    for timestamp in candidates:
        key = round(timestamp, 3)
        if key in tried:
            continue
        tried.add(key)
        frame_bytes = _extract_frame_png(video_path, timestamp)
        if frame_bytes and _save_webp(frame_bytes, thumb_path, max_width, quality):
            return True

    logger.warning(f"Thumbnail generation failed for {video_path}")
    return False


def _legacy_thumbnail_paths(video_path: str) -> List[str]:
    base = os.path.splitext(video_path)[0]
    return [base + "_thumb.jpg", base + "_thumb.jpeg"]


def generate_video_thumbnail(
    video_id: int,
    video_path: str,
    *,
    timelapses_path: Optional[str] = None,
) -> Optional[str]:
    """Generate a WebP thumbnail for a video row and persist its path."""
    thumb_path = get_video_thumbnail_path(video_path)
    if not generate_thumbnail_file(video_path, thumb_path):
        return None

    if timelapses_path is None:
        from .import_service import get_timelapses_path
        timelapses_path = get_timelapses_path()

    try:
        rel_thumb = os.path.relpath(thumb_path, timelapses_path)
    except ValueError:
        rel_thumb = thumb_path

    old_thumb_abs = ""
    try:
        from ..database import get_db
        with get_db() as conn:
            row = conn.execute(
                "SELECT thumbnail_path FROM processed_videos WHERE id = ?",
                (video_id,),
            ).fetchone()
            if row and row[0]:
                from ..helpers.file_helpers import resolve_video_path
                old_thumb_abs = resolve_video_path(row[0])
            conn.execute(
                "UPDATE processed_videos SET thumbnail_path = ? WHERE id = ?",
                (rel_thumb, video_id),
            )
    except Exception as e:
        logger.warning(f"Could not save thumbnail path for video {video_id}: {e}")

    # Remove legacy JPEG thumbnails once the WebP thumbnail exists.
    legacy_candidates = list(_legacy_thumbnail_paths(video_path))
    if old_thumb_abs and old_thumb_abs.lower().endswith((".jpg", ".jpeg")):
        legacy_candidates.append(old_thumb_abs)
    for legacy in dict.fromkeys(legacy_candidates):
        if os.path.normcase(os.path.abspath(legacy)) == os.path.normcase(os.path.abspath(thumb_path)):
            continue
        if os.path.isfile(legacy):
            try:
                os.remove(legacy)
            except OSError as e:
                logger.warning(f"Could not remove legacy thumbnail {legacy}: {e}")

    logger.info(f"Generated thumbnail for video {video_id}: {thumb_path}")
    return thumb_path
