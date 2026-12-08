"""
Utility functions for timezone-aware datetime handling
"""
from datetime import datetime, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo
import logging
import os

logger = logging.getLogger(__name__)

# Resolved zones are cached per TZ value so get_local_timezone() stays cheap on
# the hot paths (scheduling, capture, overlay rendering).
_tz_cache: dict = {}


def _system_local_timezone() -> tzinfo:
    """Best-effort resolution of the host's local timezone.

    Used when TZ is unset: a named zone (DST-aware) is preferred, resolved from
    the /etc/localtime symlink; otherwise the OS's current offset is used."""
    try:
        localtime = Path("/etc/localtime")
        if localtime.is_symlink():
            target = os.path.realpath(str(localtime))
            if "zoneinfo/" in target:
                return ZoneInfo(target.split("zoneinfo/", 1)[1])
    except Exception:
        pass
    try:
        local = datetime.now().astimezone().tzinfo
        if local is not None:
            return local
    except Exception:
        pass
    return ZoneInfo("UTC")


def get_local_timezone() -> tzinfo:
    """The timezone used for all local-time operations.

    Honours the TZ environment variable. When TZ is unset (common when running
    from source) it falls back to the host's local timezone rather than UTC, so
    overlays and scheduling match the machine's clock. The Docker image sets
    TZ=Etc/UTC, so containerised deployments keep the documented default.

    Returns:
        tzinfo: The configured (or system) timezone
    """
    tz_str = (os.getenv('TZ') or '').strip()
    key = tz_str or '__system__'
    cached = _tz_cache.get(key)
    if cached is not None:
        return cached

    if tz_str:
        try:
            tz = ZoneInfo(tz_str)
        except Exception:
            logger.warning(f"Invalid TZ '{tz_str}'; using the system timezone")
            tz = _system_local_timezone()
    else:
        tz = _system_local_timezone()
        logger.info(f"TZ not set; using the system timezone {tz}")

    _tz_cache[key] = tz
    return tz


def get_now() -> datetime:
    """
    Get current datetime in the configured timezone.
    This should be used instead of datetime.now() to ensure timezone awareness.
    
    Returns:
        datetime: Current datetime with timezone info
    """
    return datetime.now(get_local_timezone())


def to_iso(dt: datetime) -> str:
    """
    Convert datetime to ISO format string with timezone info.
    Ensures the datetime is timezone-aware.
    
    Args:
        dt: datetime object (timezone-aware or naive)
        
    Returns:
        str: ISO format string
    """
    if dt.tzinfo is None:
        # If naive, assume it's in the local timezone
        dt = dt.replace(tzinfo=get_local_timezone())
    return dt.isoformat()


def parse_iso(iso_string: str) -> datetime:
    """
    Parse ISO format string to timezone-aware datetime in the local timezone.
    If the string doesn't have timezone info, assumes local timezone.
    Always returns a datetime with ZoneInfo (not a fixed UTC offset) so that
    .time() returns the correct local wall-clock time across DST boundaries.
    
    Args:
        iso_string: ISO format datetime string
        
    Returns:
        datetime: Timezone-aware datetime object with local ZoneInfo
    """
    dt = datetime.fromisoformat(iso_string)
    local_tz = get_local_timezone()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=local_tz)
    else:
        # Convert from fixed UTC offset to local ZoneInfo so .time() reflects
        # the correct local wall-clock time (critical for DST transitions)
        dt = dt.astimezone(local_tz)
    return dt


def ensure_timezone_aware(dt: datetime) -> datetime:
    """
    Ensure a datetime object is timezone-aware.
    If naive, assumes local timezone.
    
    Args:
        dt: datetime object (timezone-aware or naive)
        
    Returns:
        datetime: Timezone-aware datetime object
    """
    if dt.tzinfo is None:
        return dt.replace(tzinfo=get_local_timezone())
    return dt
