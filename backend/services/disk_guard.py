"""
Disk-space guard — pauses capturing when the volume is nearly full.

The minimum-free-space threshold lives in the settings table
(`storage_min_free_gb`, set in the web UI, 0 = disabled). The value is cached
for a minute so the scheduler's fast loop doesn't query SQLite every tick.
"""
import logging
import shutil
import time
from typing import Optional

from .. import config
from ..database import get_db

logger = logging.getLogger(__name__)

_SETTINGS_TTL = 60
_cached_value: Optional[float] = None
_cached_at = 0.0


def _read_setting() -> float:
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = 'storage_min_free_gb'"
            ).fetchone()
        return float(row[0]) if row and row[0] else 0.0
    except (TypeError, ValueError):
        return 0.0
    except Exception as e:
        logger.debug(f"Could not read storage_min_free_gb: {e}")
        return 0.0


def get_min_free_gb() -> float:
    """Configured minimum free space in GB (0 = guard disabled)."""
    global _cached_value, _cached_at
    now = time.time()
    if _cached_value is None or now - _cached_at > _SETTINGS_TTL:
        _cached_value = _read_setting()
        _cached_at = now
    return _cached_value


def set_min_free_gb(value: float) -> None:
    """Persist the threshold and invalidate the cache."""
    global _cached_value, _cached_at
    from ..utils import get_now, to_iso
    now_str = to_iso(get_now())
    with get_db() as conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            ('storage_min_free_gb', str(value), now_str),
        )
    _cached_value = None
    _cached_at = 0.0


def free_bytes(path: str) -> Optional[int]:
    try:
        return shutil.disk_usage(path).free
    except OSError as e:
        logger.debug(f"Could not read disk usage for {path}: {e}")
        return None


def disk_is_low(path: Optional[str] = None) -> bool:
    """True when free space on the captures volume is below the threshold."""
    minimum = get_min_free_gb()
    if minimum <= 0:
        return False
    if path is None:
        from .import_service import get_captures_path
        path = get_captures_path()
    free = free_bytes(path)
    if free is None:
        return False  # unreadable disk stats must never block capturing
    low = free < minimum * (1024 ** 3)
    if low:
        logger.warning(
            f"Storage guard: only {free / (1024 ** 3):.2f} GB free on {path} "
            f"(minimum {minimum:.1f} GB) — capture paused"
        )
    return low
