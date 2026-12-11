"""
Current weather conditions for text overlays, via Open-Meteo.

Open-Meteo needs no API key and no account. Each job that carries a location
(latitude/longitude) gets its conditions fetched once per capture and stored
with the capture row, so timelapse overlays can show the weather *at capture
time* rather than whatever it is today. Lookups are cached in memory for a
few minutes so a fast-capturing job doesn't hammer the API.

The displayed unit system is a global setting (`weather_units`, metric by
default). Open-Meteo converts temperatures, wind speeds and precipitation for
us; pressure and visibility are converted here. Cloud base is estimated from
the temperature/dew-point spread. Every stored capture records the units it
was fetched in, so switching units never relabels older frames.
"""
import json
import logging
import threading
import time as _time
from typing import Dict, Optional, Tuple
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..database import get_db
from ..helpers.template_vars import WEATHER_OVERLAY_VARS
from ..utils import get_now, to_iso

logger = logging.getLogger(__name__)

CACHE_TTL = 600        # seconds a successful lookup stays fresh
FAILURE_TTL = 120      # seconds a failed lookup is remembered

# Global units setting (stored in the settings table)
SETTINGS_KEY = "weather_units"
UNITS_METRIC = "metric"
UNITS_IMPERIAL = "imperial"
VALID_UNITS = (UNITS_METRIC, UNITS_IMPERIAL)

# Open-Meteo conversion parameters per unit system. Temperatures, wind speeds
# and precipitation come back already converted; pressure and visibility are
# converted locally (Open-Meteo always returns them in hPa and metres).
_UNIT_PARAMS = {
    UNITS_METRIC: {
        "temperature_unit": "celsius",
        "wind_speed_unit": "kmh",
        "precipitation_unit": "mm",
    },
    UNITS_IMPERIAL: {
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
        "precipitation_unit": "inch",
    },
}

# The `current` fields requested on every lookup. Keep this in sync with
# `format_current()` and `WEATHER_OVERLAY_VARS`.
_CURRENT_FIELDS = (
    "temperature_2m,relative_humidity_2m,apparent_temperature,dew_point_2m,"
    "wind_speed_10m,wind_gusts_10m,wind_direction_10m,surface_pressure,"
    "pressure_msl,cloud_cover,precipitation,uv_index,visibility,weather_code"
)

# (latitude, longitude, units) -> (fetched_at, current block or None)
_cache: Dict[Tuple[float, float, str], Tuple[float, Optional[dict]]] = {}
_lock = threading.Lock()

# The units setting is cached briefly so the scheduler's fast loop doesn't
# query SQLite on every tick, while still picking up a change saved in the UI.
_SETTINGS_TTL = 60
_units: Optional[str] = None
_units_at = 0.0

# WMO weather interpretation codes used by Open-Meteo
WMO_CONDITIONS = {
    0: "Clear",
    1: "Mostly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Icy fog",
    51: "Light drizzle",
    53: "Drizzle",
    55: "Heavy drizzle",
    56: "Freezing drizzle",
    57: "Freezing drizzle",
    61: "Light rain",
    63: "Rain",
    65: "Heavy rain",
    66: "Freezing rain",
    67: "Freezing rain",
    71: "Light snow",
    73: "Snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Light showers",
    81: "Showers",
    82: "Heavy showers",
    85: "Snow showers",
    86: "Snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with hail",
    99: "Thunderstorm with hail",
}

_COMPASS = (
    "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
    "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
)

# 1 hPa in inches of mercury, for imperial pressure
_HPA_TO_INHG = 0.0295299830714
_METRES_PER_MILE = 1609.344


def conditions_text(code) -> str:
    """Human-readable conditions for a WMO weather code."""
    if code is None:
        return ""
    try:
        return WMO_CONDITIONS.get(int(code), "Unknown")
    except (TypeError, ValueError):
        return ""


def wind_direction_text(degrees) -> str:
    """Compass point for a wind direction in degrees (e.g. 225 -> 'SW')."""
    try:
        deg = float(degrees)
    except (TypeError, ValueError):
        return ""
    return _COMPASS[int((deg % 360) / 22.5 + 0.5) % 16]


def normalize_units(value) -> str:
    """Coerce a stored/requested value to a known unit system."""
    return UNITS_IMPERIAL if str(value or "").strip().lower() in (
        UNITS_IMPERIAL, "us", "fahrenheit",
    ) else UNITS_METRIC


# ---------------------------------------------------------------------------
# Global units setting
# ---------------------------------------------------------------------------

def _read_units() -> str:
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (SETTINGS_KEY,)
            ).fetchone()
        return normalize_units(row[0] if row else None)
    except Exception as e:
        logger.debug(f"Could not read {SETTINGS_KEY}: {e}")
        return UNITS_METRIC


def get_units() -> str:
    """The configured weather unit system ('metric' or 'imperial')."""
    global _units, _units_at
    now = _time.time()
    if _units is None or now - _units_at > _SETTINGS_TTL:
        _units = _read_units()
        _units_at = now
    return _units


def set_units(value: str) -> str:
    """Persist the unit system, refresh the cache and drop cached lookups."""
    global _units, _units_at
    units = normalize_units(value)
    now = to_iso(get_now())
    with get_db() as conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (SETTINGS_KEY, units, now),
        )
    _units = units
    _units_at = _time.time()
    clear_cache()
    return units


def clear_cache() -> None:
    with _lock:
        _cache.clear()


# ---------------------------------------------------------------------------
# Overlay formatting
# ---------------------------------------------------------------------------

def _num(current: dict, key: str) -> Optional[float]:
    try:
        return float(current.get(key))
    except (TypeError, ValueError):
        return None


def _temperature_text(value: Optional[float], unit: str) -> str:
    return f"{value:.1f}{unit}" if value is not None else ""


def _speed_text(value: Optional[float], unit: str) -> str:
    return f"{value:.0f} {unit}" if value is not None else ""


def _pressure_text(value: Optional[float], units: str) -> str:
    if value is None:
        return ""
    if units == UNITS_IMPERIAL:
        return f"{value * _HPA_TO_INHG:.2f} inHg"
    return f"{value:.0f} hPa"


def _visibility_text(value: Optional[float], units: str) -> str:
    if value is None:
        return ""
    if units == UNITS_IMPERIAL:
        return f"{value / _METRES_PER_MILE:.1f} mi"
    return f"{value / 1000.0:.1f} km"


def _cloud_base_text(
    temperature: Optional[float], dew_point: Optional[float], units: str,
) -> str:
    """Estimated convective cloud base above ground level.

    The standard lapse-rate approximation uses 125 metres per °C of
    temperature/dew-point spread, or 1,000 feet per 4.4 °F. It is an estimate,
    not the observed base of stratiform, frontal or orographic clouds.
    """
    if temperature is None or dew_point is None:
        return ""
    spread = max(0.0, temperature - dew_point)
    if units == UNITS_IMPERIAL:
        return f"{spread / 4.4 * 1000.0:.0f} ft"
    return f"{spread * 125.0:.0f} m"


EMPTY_WEATHER_VARS: Dict[str, str] = {key: "" for key in WEATHER_OVERLAY_VARS}

# Raw Open-Meteo fields whose names cannot collide with formatted overlay
# variables. `pressure_msl` and `visibility` occur in both shapes and are
# handled separately below.
_AMBIGUOUS_FIELDS = ("pressure_msl", "visibility")
_RAW_FIELD_MARKERS = tuple(
    field for field in _CURRENT_FIELDS.split(",") if field not in _AMBIGUOUS_FIELDS
)
_FORMATTED_FIELD_MARKERS = tuple(
    key for key in WEATHER_OVERLAY_VARS if key not in _AMBIGUOUS_FIELDS
)


def format_current(current: dict, units: Optional[str] = None) -> Dict[str, str]:
    """The overlay variable dict for Open-Meteo's `current` block.

    Values carry their units so templates read naturally, e.g.
    ``{temp} {conditions}`` -> ``12.3°C Partly cloudy``.

    `units` defaults to the units recorded on the stored payload (or metric for
    older rows), which keeps old captures labelled correctly after a switch.
    """
    if units is None:
        units = current.get("_units") if isinstance(current, dict) else None
    units = normalize_units(units)

    temp_unit = "°F" if units == UNITS_IMPERIAL else "°C"
    wind_unit = "mph" if units == UNITS_IMPERIAL else "km/h"
    precip_unit = "in" if units == UNITS_IMPERIAL else "mm"
    precip_decimals = 2 if units == UNITS_IMPERIAL else 1

    humidity = _num(current, "relative_humidity_2m")
    clouds = _num(current, "cloud_cover")
    precip = _num(current, "precipitation")
    uv = _num(current, "uv_index")

    return {
        "temp": _temperature_text(_num(current, "temperature_2m"), temp_unit),
        "feels_like": _temperature_text(_num(current, "apparent_temperature"), temp_unit),
        "humidity": f"{humidity:.0f}%" if humidity is not None else "",
        "dew_point": _temperature_text(_num(current, "dew_point_2m"), temp_unit),
        "wind": _speed_text(_num(current, "wind_speed_10m"), wind_unit),
        "gusts": _speed_text(_num(current, "wind_gusts_10m"), wind_unit),
        "wind_dir": wind_direction_text(current.get("wind_direction_10m")),
        "pressure": _pressure_text(_num(current, "surface_pressure"), units),
        "pressure_msl": _pressure_text(_num(current, "pressure_msl"), units),
        "clouds": f"{clouds:.0f}%" if clouds is not None else "",
        "cloud_base": _cloud_base_text(
            _num(current, "temperature_2m"), _num(current, "dew_point_2m"), units,
        ),
        "precip": (
            f"{precip:.{precip_decimals}f} {precip_unit}" if precip is not None else ""
        ),
        "uv": f"{uv:.1f}" if uv is not None else "",
        "visibility": _visibility_text(_num(current, "visibility"), units),
        "conditions": conditions_text(current.get("weather_code")),
    }


def _raw_json(current: dict, units: str) -> str:
    """Serialise the raw payload, tagging it with the units it was fetched in."""
    stored = dict(current)
    stored["_units"] = units
    return json.dumps(stored, separators=(",", ":"))


def variables_from_stored(stored) -> Dict[str, str]:
    """Overlay variables from a capture's stored weather JSON.

    Supports both shapes seen in the wild: the raw Open-Meteo `current` block
    written by the capture service, and older/formatted flat variable dicts.
    Missing values stay empty so a template never leaks a literal token.
    """
    if not isinstance(stored, dict):
        return dict(EMPTY_WEATHER_VARS)

    # A real API payload normally has several raw-only fields. Check these
    # first so the colliding raw `pressure_msl`/`visibility` values can never
    # make it look like a formatted variable dict.
    if any(key in stored for key in _RAW_FIELD_MARKERS):
        return format_current(stored)

    # Sparse formatted snapshots are valid too — including ones containing
    # only newer variables such as `gusts` or `wind_dir`.
    formatted = any(key in stored for key in _FORMATTED_FIELD_MARKERS)
    if any(key in stored for key in _AMBIGUOUS_FIELDS):
        # With only ambiguous keys, numeric values identify a sparse raw
        # payload; formatted values are strings carrying their units.
        formatted = formatted or not any(
            isinstance(stored.get(key), (int, float)) and not isinstance(stored.get(key), bool)
            for key in _AMBIGUOUS_FIELDS
        )
    if formatted:
        result = dict(EMPTY_WEATHER_VARS)
        for key in WEATHER_OVERLAY_VARS:
            value = stored.get(key)
            if value not in (None, ""):
                result[key] = str(value)
        return result

    return format_current(stored)


# ---------------------------------------------------------------------------
# API access
# ---------------------------------------------------------------------------

def _fetch_current(latitude: float, longitude: float,
                   units: str = UNITS_METRIC) -> Optional[dict]:
    """One best-effort Open-Meteo request. Returns its `current` block."""
    params = urlencode({
        "latitude": f"{latitude:.4f}",
        "longitude": f"{longitude:.4f}",
        "current": _CURRENT_FIELDS,
        "timezone": "auto",
        **_UNIT_PARAMS[normalize_units(units)],
    })
    req = Request(
        f"https://api.open-meteo.com/v1/forecast?{params}",
        headers={"User-Agent": "meteocam"},
    )
    with urlopen(req, timeout=8) as resp:  # noqa: S310 - fixed https host
        data = json.loads(resp.read())
    current = data.get("current")
    return current if isinstance(current, dict) and current else None


def get_current_variables(
    latitude: float,
    longitude: float,
    units: Optional[str] = None,
) -> Tuple[Dict[str, str], Optional[str]]:
    """Cached conditions for a location.

    Returns ``(variables, raw_json)`` where ``variables`` maps to the overlay
    template fields and ``raw_json`` is meant to be stored on the capture row
    (None when the lookup failed). On failure the variables are all empty, so
    overlays degrade gracefully instead of failing the capture.
    """
    units = get_units() if units is None else normalize_units(units)
    key = (round(float(latitude), 3), round(float(longitude), 3), units)
    now = _time.time()

    with _lock:
        cached = _cache.get(key)
        if cached:
            fetched_at, current = cached
            ttl = CACHE_TTL if current is not None else FAILURE_TTL
            if now - fetched_at < ttl:
                if current is None:
                    return dict(EMPTY_WEATHER_VARS), None
                return format_current(current, units), _raw_json(current, units)

    # Fetch outside the lock so concurrent captures don't serialize on network IO
    try:
        current = _fetch_current(latitude, longitude, units)
    except Exception as e:
        logger.warning(f"Weather lookup failed for {key}: {e}")
        current = None

    with _lock:
        _cache[key] = (now, current)

    if current is None:
        return dict(EMPTY_WEATHER_VARS), None
    return format_current(current, units), _raw_json(current, units)


def geocode(query: str, count: int = 5) -> list:
    """City/town search via Open-Meteo's geocoder (for the job location picker)."""
    params = urlencode({"name": query, "count": count, "language": "en", "format": "json"})
    req = Request(
        f"https://geocoding-api.open-meteo.com/v1/search?{params}",
        headers={"User-Agent": "meteocam"},
    )
    with urlopen(req, timeout=8) as resp:  # noqa: S310 - fixed https host
        data = json.loads(resp.read())

    results = []
    for item in data.get("results") or []:
        try:
            results.append({
                "name": item.get("name", ""),
                "country": item.get("country", ""),
                "admin1": item.get("admin1", ""),
                "latitude": float(item["latitude"]),
                "longitude": float(item["longitude"]),
            })
        except (KeyError, TypeError, ValueError):
            continue
    return results
