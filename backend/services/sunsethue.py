"""
Sunsethue sunrise/sunset quality forecasts for text overlays.

Unlike the Open-Meteo weather lookup, Sunsethue needs an API key: the user
pastes one into Settings, it is stored in the settings table
(`sunsethue_api_key`), and it is sent as the `x-api-key` header. Each job with
a location gets the forecast for its sunrise/sunset fetched once per capture
and stored with the capture row, so timelapse overlays can show what was
predicted for that day's light — even for frames captured earlier.

The API covers today plus two days and only updates a few times a day, so
successful lookups are cached per location/day/event for a while (the provider
explicitly allows caching per grid cell between model runs).
"""
import json
import logging
import threading
import time as _time
from datetime import date, datetime, timedelta
from typing import Dict, Optional, Tuple
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..database import get_db
from ..utils import get_now, to_iso

logger = logging.getLogger(__name__)

API_BASE = "https://api.sunsethue.com/event"
SETTINGS_KEY = "sunsethue_api_key"

# Sunsethue refreshes its model ~4x/day and explicitly allows caching a
# forecast per grid cell for six hours, so a successful lookup is kept that
# long (and a failure for five minutes to avoid hammering the API).
CACHE_TTL = 6 * 3600
FAILURE_TTL = 300

# The provider's forecast horizon: today plus the next two days.
FORECAST_HORIZON_DAYS = 2

# Overlay variables exposed to templates (see helpers.template_vars).
EVENT_TYPES = ("sunrise", "sunset")

# (latitude, longitude, date, type) -> (fetched_at, data_block or None)
_cache: Dict[Tuple[float, float, str, str], Tuple[float, Optional[dict]]] = {}
_lock = threading.Lock()

# The API key is cached briefly so the scheduler's fast loop doesn't query
# SQLite on every tick, while still picking up a key saved in the UI.
_API_KEY_TTL = 60
_api_key: Optional[str] = None
_api_key_at = 0.0


# ---------------------------------------------------------------------------
# API key (stored in the settings table)
# ---------------------------------------------------------------------------

def _read_api_key() -> str:
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (SETTINGS_KEY,)
            ).fetchone()
        return (row[0] or "").strip() if row else ""
    except Exception as e:
        logger.debug(f"Could not read {SETTINGS_KEY}: {e}")
        return ""


def get_api_key() -> str:
    """The configured Sunsethue API key ('' when unset)."""
    global _api_key, _api_key_at
    now = _time.time()
    if _api_key is None or now - _api_key_at > _API_KEY_TTL:
        _api_key = _read_api_key()
        _api_key_at = now
    return _api_key or ""


def set_api_key(value: str) -> None:
    """Persist the API key, refresh the cache and drop cached forecasts."""
    global _api_key, _api_key_at
    value = (value or "").strip()
    now = to_iso(get_now())
    with get_db() as conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (SETTINGS_KEY, value, now),
        )
    _api_key = value
    _api_key_at = _time.time()
    clear_cache()


def clear_cache() -> None:
    with _lock:
        _cache.clear()


# ---------------------------------------------------------------------------
# Forecast formatting
# ---------------------------------------------------------------------------

EMPTY_SUNSETHUE_VARS: Dict[str, str] = {
    f"{event}_{field}": ""
    for event in EVENT_TYPES
    for field in ("quality", "quality_text", "cloud_cover")
}


def _num(value) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _format_event(event: str, data: Optional[dict]) -> Dict[str, str]:
    """Overlay variables for one event's `data` block.

    Quality and cloud cover arrive normalized to 0..1 and are rendered as
    whole percentages so templates read naturally, e.g. ``{sunset_quality}``
    -> ``78%``."""
    if not isinstance(data, dict):
        return {
            f"{event}_quality": "",
            f"{event}_quality_text": "",
            f"{event}_cloud_cover": "",
        }
    quality = _num(data.get("quality"))
    cloud = _num(data.get("cloud_cover"))
    text = data.get("quality_text")
    return {
        f"{event}_quality": f"{quality * 100:.0f}%" if quality is not None else "",
        f"{event}_quality_text": str(text) if text else "",
        f"{event}_cloud_cover": f"{cloud * 100:.0f}%" if cloud is not None else "",
    }


def format_forecast(blocks: Optional[dict]) -> Dict[str, str]:
    """Overlay variables for the stored forecast, e.g.
    ``{'sunrise': <data>, 'sunset': <data>}``. Missing pieces stay empty so
    an unresolved variable degrades gracefully instead of failing the render.
    """
    result = dict(EMPTY_SUNSETHUE_VARS)
    if isinstance(blocks, dict):
        result.update(_format_event("sunrise", blocks.get("sunrise")))
        result.update(_format_event("sunset", blocks.get("sunset")))
    return result


# ---------------------------------------------------------------------------
# API access
# ---------------------------------------------------------------------------

def _as_date_str(value) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


def _as_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def is_within_horizon(day) -> bool:
    """True when Sunsethue can still forecast the given local day.

    The API only covers today through today+2, so callers use this to avoid
    spending requests on dates the provider cannot answer for."""
    try:
        target = _as_date(day)
    except (TypeError, ValueError):
        return False
    today = get_now().date()
    return today <= target <= today + timedelta(days=FORECAST_HORIZON_DAYS)


def _fetch_event(latitude: float, longitude: float, date_str: str,
                 event_type: str, api_key: str) -> Optional[dict]:
    """One best-effort Sunsethue request. Returns the `data` block."""
    params = urlencode({
        "latitude": f"{latitude:.4f}",
        "longitude": f"{longitude:.4f}",
        "date": date_str,
        "type": event_type,
    })
    req = Request(
        f"{API_BASE}?{params}",
        headers={"x-api-key": api_key, "User-Agent": "meteocam"},
    )
    with urlopen(req, timeout=8) as resp:  # noqa: S310 - fixed https host
        payload = json.loads(resp.read())
    data = payload.get("data")
    return data if isinstance(data, dict) and data else None


def _get_event_cached(latitude: float, longitude: float, date_str: str,
                      event_type: str, api_key: str) -> Optional[dict]:
    key = (round(float(latitude), 3), round(float(longitude), 3), date_str, event_type)
    now = _time.time()

    with _lock:
        cached = _cache.get(key)
        if cached:
            fetched_at, data = cached
            ttl = CACHE_TTL if data is not None else FAILURE_TTL
            if now - fetched_at < ttl:
                return data

    # Fetch outside the lock so concurrent captures don't serialize on network IO
    try:
        data = _fetch_event(latitude, longitude, date_str, event_type, api_key)
    except Exception as e:
        logger.warning(f"Sunsethue lookup failed for {key}: {e}")
        data = None

    with _lock:
        _cache[key] = (now, data)
    return data


def get_forecast_variables(
    latitude: float,
    longitude: float,
    day,
    api_key: Optional[str] = None,
) -> Tuple[Dict[str, str], Optional[str]]:
    """Forecast for a location and day.

    Returns ``(variables, raw_json)`` where ``variables`` maps to the overlay
    template fields and ``raw_json`` is meant to be stored on the capture row
    (None when the key is unset or every lookup failed). On failure the
    variables are all empty so overlays degrade gracefully.
    """
    key = api_key if api_key is not None else get_api_key()
    if not key:
        return dict(EMPTY_SUNSETHUE_VARS), None

    date_str = _as_date_str(day)
    blocks: Dict[str, Optional[dict]] = {}
    for event_type in EVENT_TYPES:
        blocks[event_type] = _get_event_cached(latitude, longitude, date_str, event_type, key)

    if all(value is None for value in blocks.values()):
        return dict(EMPTY_SUNSETHUE_VARS), None
    return format_forecast(blocks), json.dumps(blocks, separators=(",", ":"))


def test_api_key(api_key: str) -> Tuple[bool, str]:
    """Validate an API key with a lightweight request (no model credits).

    Uses ``forecast=false`` so setup costs only the cheap timing lookup, and a
    fixed well-known location/day so the result does not depend on the job.
    """
    key = (api_key or "").strip()
    if not key:
        return False, "Enter an API key first"
    params = urlencode({
        "latitude": "50.0755",
        "longitude": "14.4378",
        "date": get_now().date().isoformat(),
        "type": "sunset",
        "forecast": "false",
    })
    req = Request(
        f"{API_BASE}?{params}",
        headers={"x-api-key": key, "User-Agent": "meteocam"},
    )
    try:
        with urlopen(req, timeout=8) as resp:  # noqa: S310 - fixed https host
            payload = json.loads(resp.read())
    except Exception as e:
        return False, _describe_error(e)
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return True, "Sunsethue API key is valid"
    return False, "Unexpected response from Sunsethue"


def _describe_error(exc: Exception) -> str:
    """Human-readable message for a failed Sunsethue request."""
    from urllib.error import HTTPError

    if isinstance(exc, HTTPError):
        if exc.code in (401, 403):
            return "Invalid API key"
        if exc.code == 429:
            return "Rate limit reached — try again later"
        try:
            body = json.loads(exc.read())
            message = body.get("message")
            if message:
                return f"Sunsethue error: {message}"
        except Exception:
            pass
        return f"Sunsethue request failed (HTTP {exc.code})"
    return f"Could not reach Sunsethue: {exc}"
