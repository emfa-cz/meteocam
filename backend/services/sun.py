"""
Sunrise, sunset and solar-elevation maths.

Pure-Python implementation of the NOAA solar equations (the simplified
spreadsheet model) — accurate to roughly a minute, which is far more than
needed for scheduling captures or rendering `{sunrise}` / `{sunset}` overlay
variables. No dependencies, no network calls.
"""
import math
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional, Tuple

# Standard zenith used for sunrise/sunset (sun's upper limb + refraction)
SUNRISE_ZENITH = 90.833


def _fractional_year(dt: datetime) -> float:
    """NOAA fractional year gamma (radians) for the given instant (UTC)."""
    day_of_year = dt.timetuple().tm_yday
    hour = dt.hour + dt.minute / 60.0 + dt.second / 3600.0
    return 2.0 * math.pi / 365.0 * (day_of_year - 1 + (hour - 12.0) / 24.0)


def _declination_and_eqtime(gamma: float) -> Tuple[float, float]:
    """(solar declination in radians, equation of time in minutes)."""
    decl = (
        0.006918
        - 0.399912 * math.cos(gamma) + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2 * gamma) + 0.000907 * math.sin(2 * gamma)
        - 0.002697 * math.cos(3 * gamma) + 0.001480 * math.sin(3 * gamma)
    )
    eqtime = 229.18 * (
        0.000075
        + 0.001868 * math.cos(gamma) - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2 * gamma) - 0.040849 * math.sin(2 * gamma)
    )
    return decl, eqtime


def solar_elevation(dt: datetime, latitude: float, longitude: float) -> float:
    """Approximate solar elevation in degrees for an aware datetime."""
    utc = dt.astimezone(timezone.utc)
    gamma = _fractional_year(utc)
    decl, eqtime = _declination_and_eqtime(gamma)

    time_offset = eqtime + 4.0 * longitude
    true_solar_minutes = utc.hour * 60.0 + utc.minute + utc.second / 60.0 + time_offset
    hour_angle = math.radians(true_solar_minutes / 4.0 - 180.0)

    lat_r = math.radians(latitude)
    cos_zenith = (
        math.sin(lat_r) * math.sin(decl)
        + math.cos(lat_r) * math.cos(decl) * math.cos(hour_angle)
    )
    cos_zenith = max(-1.0, min(1.0, cos_zenith))
    return 90.0 - math.degrees(math.acos(cos_zenith))


def is_daylight(dt: datetime, latitude: float, longitude: float) -> bool:
    """True while the sun is above the horizon (standard sunrise definition)."""
    return solar_elevation(dt, latitude, longitude) > (90.0 - SUNRISE_ZENITH)


def sunrise_sunset(
    day: date,
    latitude: float,
    longitude: float,
    tz,
) -> Optional[Tuple[datetime, datetime]]:
    """(sunrise, sunset) as aware datetimes in `tz` for the given local day.

    Returns None when the sun stays entirely below or above the horizon that
    day (polar night / midnight sun) — callers decide what that means for them,
    e.g. via `is_polar_day()`.
    """
    noon_utc = datetime.combine(day, time(12, 0), tzinfo=tz).astimezone(timezone.utc)
    gamma = _fractional_year(noon_utc)
    decl, eqtime = _declination_and_eqtime(gamma)

    lat_r = math.radians(latitude)
    cos_hour_angle = (
        math.cos(math.radians(SUNRISE_ZENITH)) / (math.cos(lat_r) * math.cos(decl))
        - math.tan(lat_r) * math.tan(decl)
    )
    if cos_hour_angle >= 1.0 or cos_hour_angle <= -1.0:
        return None

    hour_angle_deg = math.degrees(math.acos(cos_hour_angle))
    sunrise_min = (720.0 - 4.0 * (longitude + hour_angle_deg) - eqtime) % 1440.0
    sunset_min = (720.0 - 4.0 * (longitude - hour_angle_deg) - eqtime) % 1440.0

    utc_midnight = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    sunrise = _local_on_day(utc_midnight + timedelta(minutes=sunrise_min), tz, day)
    sunset = _local_on_day(utc_midnight + timedelta(minutes=sunset_min), tz, day)
    return sunrise, sunset


def _local_on_day(moment: datetime, tz, day: date) -> datetime:
    """Shift a UTC instant by whole days until it lands on the intended local
    calendar day — solar events east/west of the UTC date line can otherwise
    resolve to the neighbouring day (e.g. Sydney's sunrise is ~18:40 UTC on
    the *previous* date)."""
    local = moment.astimezone(tz)
    while local.date() > day:
        local -= timedelta(days=1)
    while local.date() < day:
        local += timedelta(days=1)
    return local


def is_polar_day(day: date, latitude: float, longitude: float, tz) -> bool:
    """True when the sun never sets that day (midnight sun); False when it
    never rises (polar night). Only meaningful where `sunrise_sunset` is None."""
    noon = datetime.combine(day, time(12, 0), tzinfo=tz)
    return solar_elevation(noon, latitude, longitude) > 0.0
