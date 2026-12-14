"""Template variables for YouTube upload titles and descriptions.

YouTube metadata is rendered from the *captures* that make up a video, not
from the moment the build happens. A nightly build that runs at 00:05 for the
previous day's snapshots must therefore still say ``24.11.2026`` on YouTube.

The variables here are deliberately separate from the capture naming and text
overlay variables: YouTube titles/descriptions can contain punctuation,
spaces and newlines that would be invalid in a filename, and the useful set of
values is different (video duration, resolution, etc.).
"""
from datetime import datetime
import re
from typing import Any, Dict, Optional

from ..utils import get_now, parse_iso

DEFAULT_YOUTUBE_TITLE_TEMPLATE = "{job_name} - {capture_date}"
DEFAULT_YOUTUBE_DESCRIPTION_TEMPLATE = (
    "Timelapse of {job_name} from {capture_date}.\n\n"
    "{total_frames} frames | {duration} | {resolution} | {fps} fps"
)
DEFAULT_YOUTUBE_CATEGORY_ID = "22"  # People & Blogs
DEFAULT_YOUTUBE_PRIVACY_STATUS = "unlisted"

# (token, description) — keep in sync with the Settings/docs table.
YOUTUBE_TEMPLATE_VARS = [
    ("job_name", "Job name"),
    ("video_name", "Meteocam video name"),
    ("video_id", "Meteocam video ID"),
    ("capture_date", "Capture date, e.g. 24.11.2026 (or a date range)"),
    ("capture_date_iso", "Capture date as YYYY-MM-DD (or a date range)"),
    ("capture_date_compact", "Capture date as YYYYMMDD (or a date range)"),
    ("capture_start_date", "First capture date, e.g. 24.11.2026"),
    ("capture_end_date", "Last capture date, e.g. 24.11.2026"),
    ("date", "First capture date as YYYY-MM-DD"),
    ("time", "First capture time, e.g. 00:05"),
    ("datetime", "First capture date and time"),
    ("year", "Year of the first capture"),
    ("month", "Month of the first capture (01-12)"),
    ("day", "Day of the first capture (01-31)"),
    ("hour", "Hour of the first capture (00-23)"),
    ("minute", "Minute of the first capture (00-59)"),
    ("frames", "Number of frames in the video"),
    ("total_frames", "Alias for {frames}"),
    ("duration", "Video duration as H:MM:SS"),
    ("duration_seconds", "Video duration in seconds"),
    ("resolution", "Video resolution, e.g. 1920x1080"),
    ("fps", "Video framerate"),
]
YOUTUBE_TEMPLATE_VAR_NAMES = {name for name, _ in YOUTUBE_TEMPLATE_VARS}

_TOKEN_RE = re.compile(r"\{([^{}]+)\}")


def validate_youtube_template(
    template: str,
    field_name: str,
    max_length: int,
    allow_empty: bool = False,
) -> Optional[str]:
    """Return an error message for an invalid YouTube metadata template."""
    if template is None:
        template = ""
    template = str(template)
    if not template.strip():
        if allow_empty:
            return None
        return f"{field_name} must not be empty"
    if len(template) > max_length:
        return f"{field_name} must be {max_length} characters or fewer"

    for token in _TOKEN_RE.findall(template):
        if token not in YOUTUBE_TEMPLATE_VAR_NAMES:
            valid = ", ".join(f"{{{name}}}" for name in sorted(YOUTUBE_TEMPLATE_VAR_NAMES))
            return f"Unknown variable {{{token}}} in {field_name}. Valid variables: {valid}"

    # Reject stray braces rather than letting str.format() fail at upload time.
    without_tokens = _TOKEN_RE.sub("", template)
    if "{" in without_tokens or "}" in without_tokens:
        return f"Unmatched braces in {field_name}"
    return None


class _KeepMissing(dict):
    """format_map() helper: leave unexpected tokens intact instead of raising."""

    def __missing__(self, key):  # pragma: no cover - validation catches these
        return "{" + key + "}"


def render_youtube_template(template: str, variables: Dict[str, Any]) -> str:
    """Render a validated template with the supplied variables."""
    return str(template or "").format_map(_KeepMissing(variables))


def _parse_optional(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return parse_iso(value)
    except (TypeError, ValueError):
        return None


def _format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds or 0)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _date_range(start: datetime, end: datetime, fmt: str, separator: str) -> str:
    first = start.strftime(fmt)
    last = end.strftime(fmt)
    return first if first == last else f"{first}{separator}{last}"


def build_youtube_template_vars(job: Dict[str, Any], video: Dict[str, Any]) -> Dict[str, str]:
    """Build the template variables for one video.

    Capture timestamps are taken from the video row (``start_time`` and
    ``end_time`` are the actual first/last capture times written by the build),
    so the capture date stays correct even when rendering finishes after
    midnight.
    """
    job = dict(job or {})
    video = dict(video or {})

    start = (
        _parse_optional(video.get("start_time"))
        or _parse_optional(video.get("created_at"))
        or get_now()
    )
    end = _parse_optional(video.get("end_time")) or start

    total_frames = int(video.get("total_frames") or 0)
    duration_seconds = float(video.get("duration_seconds") or 0)

    variables = {
        "job_name": job.get("name") or video.get("job_name") or "",
        "video_name": video.get("name") or "",
        "video_id": str(video.get("id") or ""),
        "capture_date": _date_range(start, end, "%d.%m.%Y", " - "),
        "capture_date_iso": _date_range(start, end, "%Y-%m-%d", " - "),
        "capture_date_compact": _date_range(start, end, "%Y%m%d", "-"),
        "capture_start_date": start.strftime("%d.%m.%Y"),
        "capture_end_date": end.strftime("%d.%m.%Y"),
        "date": start.strftime("%Y-%m-%d"),
        "time": start.strftime("%H:%M"),
        "datetime": start.strftime("%Y-%m-%d %H:%M"),
        "year": start.strftime("%Y"),
        "month": start.strftime("%m"),
        "day": start.strftime("%d"),
        "hour": start.strftime("%H"),
        "minute": start.strftime("%M"),
        "frames": str(total_frames),
        "total_frames": str(total_frames),
        "duration": _format_duration(duration_seconds),
        "duration_seconds": f"{duration_seconds:.1f}",
        "resolution": video.get("resolution") or "native",
        "fps": str(video.get("framerate") or ""),
    }
    return variables
