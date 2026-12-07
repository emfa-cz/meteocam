"""
Current weather conditions for text overlays, via Open-Meteo.

Open-Meteo needs no API key and no account. Each job that carries a location
(latitude/longitude) gets its conditions fetched once per capture and stored
with the capture row, so timelapse overlays can show the weather *at capture
time* rather than whatever it is today. Lookups are cached in memory for a
few minutes so a fast-capturing job doesn't hammer the API.
"""
import json
import logging
import threading
import time as _time
from typing import Dict, Optional, Tuple
from urllib.parse import urlencode
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

CACHE_TTL = 600        # seconds a successful lookup stays fresh
FAILURE_TTL = 120      # seconds a failed lookup is remembered

_cache: Dict[Tuple[float, float], Tuple[float, Optional[dict]]] = {}
_lock = threading.Lock()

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


def conditions_text(code) -> str:
    """Human-readable conditions for a WMO weather code."""
    if code is None:
        return ""
    try:
        return WMO_CONDITIONS.get(int(code), "Unknown")
    except (TypeError, ValueError):
        return ""


def format_current(current: dict) -> Dict[str, str]:
    """The overlay variable dict for Open-Meteo's `current` block.

    Values carry their units so templates read naturally, e.g.
    ``{temp} {conditions}`` -> ``12.3°C Partly cloudy``.
    """
    def _num(key):
        value = current.get(key)
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    temp = _num("temperature_2m")
    humidity = _num("relative_humidity_2m")
    wind = _num("wind_speed_10m")
    pressure = _num("surface_pressure")

    return {
        "temp": f"{temp:.1f}°C" if temp is not None else "",
        "humidity": f"{humidity:.0f}%" if humidity is not None else "",
        "wind": f"{wind:.0f} km/h" if wind is not None else "",
        "pressure": f"{pressure:.0f} hPa" if pressure is not None else "",
        "conditions": conditions_text(current.get("weather_code")),
    }


EMPTY_WEATHER_VARS: Dict[str, str] = {
    "temp": "", "humidity": "", "wind": "", "pressure": "", "conditions": "",
}


def _fetch_current(latitude: float, longitude: float) -> Optional[dict]:
    """One best-effort Open-Meteo request. Returns its `current` block."""
    params = urlencode({
        "latitude": f"{latitude:.4f}",
        "longitude": f"{longitude:.4f}",
        "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,surface_pressure,weather_code",
        "timezone": "auto",
    })
    req = Request(
        f"https://api.open-meteo.com/v1/forecast?{params}",
        headers={"User-Agent": "meteocam"},
    )
    with urlopen(req, timeout=8) as resp:  # noqa: S310 - fixed https host
        data = json.loads(resp.read())
    current = data.get("current")
    return current if isinstance(current, dict) and current else None


def get_current_variables(latitude: float, longitude: float) -> Tuple[Dict[str, str], Optional[str]]:
    """Cached conditions for a location.

    Returns ``(variables, raw_json)`` where ``variables`` maps to the overlay
    template fields and ``raw_json`` is meant to be stored on the capture row
    (None when the lookup failed). On failure the variables are all empty, so
    overlays degrade gracefully instead of failing the capture.
    """
    key = (round(float(latitude), 3), round(float(longitude), 3))
    now = _time.time()

    with _lock:
        cached = _cache.get(key)
        if cached:
            fetched_at, current = cached
            ttl = CACHE_TTL if current is not None else FAILURE_TTL
            if now - fetched_at < ttl:
                if current is None:
                    return dict(EMPTY_WEATHER_VARS), None
                return format_current(current), json.dumps(current, separators=(",", ":"))

    # Fetch outside the lock so concurrent captures don't serialize on network IO
    try:
        current = _fetch_current(latitude, longitude)
    except Exception as e:
        logger.warning(f"Weather lookup failed for {key}: {e}")
        current = None

    with _lock:
        _cache[key] = (now, current)

    if current is None:
        return dict(EMPTY_WEATHER_VARS), None
    return format_current(current), json.dumps(current, separators=(",", ":"))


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
