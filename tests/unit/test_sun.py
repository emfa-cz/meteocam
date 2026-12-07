"""Sunrise/sunset maths and the daylight capture-window helpers.

Reference times below were cross-checked against the `astral` library (and
Open-Meteo) and match within ~2 minutes; the tolerance allows for that.
"""
from datetime import datetime, time
from zoneinfo import ZoneInfo

from backend.services import sun
from backend.services.job_state import (
    find_next_capture_in_daylight, is_dt_in_window, window_mode,
)

PRAGUE = (50.0755, 14.4378)
PRAGUE_TZ = ZoneInfo("Europe/Prague")


def _minutes(dt):
    return dt.hour * 60 + dt.minute


def test_prague_solstices():
    sr, ss = sun.sunrise_sunset(datetime(2026, 6, 21).date(), *PRAGUE, PRAGUE_TZ)
    assert abs(_minutes(sr) - (4 * 60 + 52)) <= 3
    assert abs(_minutes(ss) - (21 * 60 + 15)) <= 3

    sr, ss = sun.sunrise_sunset(datetime(2026, 12, 21).date(), *PRAGUE, PRAGUE_TZ)
    assert abs(_minutes(sr) - (7 * 60 + 58)) <= 3
    assert abs(_minutes(ss) - (16 * 60 + 1)) <= 3


def test_eastern_longitude_stays_on_the_local_day():
    """Sydney's sunrise crosses the UTC date line; the result must still land
    on the requested local calendar day."""
    day = datetime(2026, 12, 21).date()
    sr, ss = sun.sunrise_sunset(day, -33.87, 151.21, ZoneInfo("Australia/Sydney"))
    assert sr.date() == day and ss.date() == day
    assert abs(_minutes(sr) - (5 * 60 + 40)) <= 3
    assert abs(_minutes(ss) - (20 * 60 + 5)) <= 3


def test_polar_day_and_night():
    svalbard = (78.22, 15.65)
    tz = ZoneInfo("Europe/Oslo")

    june = datetime(2026, 6, 21).date()
    assert sun.sunrise_sunset(june, *svalbard, tz) is None
    assert sun.is_polar_day(june, *svalbard, tz) is True

    december = datetime(2026, 12, 21).date()
    assert sun.sunrise_sunset(december, *svalbard, tz) is None
    assert sun.is_polar_day(december, *svalbard, tz) is False


def test_is_daylight():
    noon = datetime(2026, 6, 21, 12, 0, tzinfo=PRAGUE_TZ)
    midnight = datetime(2026, 6, 21, 0, 0, tzinfo=PRAGUE_TZ)
    assert sun.is_daylight(noon, *PRAGUE)
    assert not sun.is_daylight(midnight, *PRAGUE)

    # Midnight sun: daylight at "midnight" in Svalbard in June
    svalbard_midnight = datetime(2026, 6, 21, 0, 30, tzinfo=ZoneInfo("Europe/Oslo"))
    assert sun.is_daylight(svalbard_midnight, 78.22, 15.65)


def _daylight_job():
    return {
        "id": 1,
        "name": "Weather cam",
        "start_datetime": "2026-06-01T00:00:00+02:00",
        "end_datetime": None,
        "interval_seconds": 3600,
        "latitude": PRAGUE[0],
        "longitude": PRAGUE[1],
        "daylight_only": 1,
        "time_window_enabled": 0,
    }


def test_window_mode():
    job = _daylight_job()
    assert window_mode(job) == "daylight"

    # Daylight without a location falls back to a fixed/no window
    job_no_loc = {**job, "latitude": None, "longitude": None}
    assert window_mode(job_no_loc) == "none"
    job_fixed = {**job_no_loc, "time_window_enabled": 1}
    assert window_mode(job_fixed) == "fixed"


def test_is_dt_in_window_daylight():
    job = _daylight_job()
    night = datetime(2026, 6, 21, 2, 0, tzinfo=PRAGUE_TZ)
    day = datetime(2026, 6, 21, 12, 0, tzinfo=PRAGUE_TZ)
    assert not is_dt_in_window(job, night)
    assert is_dt_in_window(job, day)


def test_find_next_capture_in_daylight_skips_the_night():
    job = _daylight_job()
    before_dawn = datetime(2026, 6, 21, 3, 0, tzinfo=PRAGUE_TZ)

    candidate = find_next_capture_in_daylight(job, before_dawn)

    assert candidate is not None
    assert sun.is_daylight(candidate, *PRAGUE)


def test_find_next_capture_in_daylight_across_polar_night():
    """During polar night nothing is scheduled; the search must simply skip
    those days instead of raising."""
    job = _daylight_job()
    job["latitude"], job["longitude"] = 78.22, 15.65

    ref = datetime(2026, 12, 21, 12, 0, tzinfo=ZoneInfo("Europe/Oslo"))
    candidate = find_next_capture_in_daylight(job, ref)
    # Either a later day (sun returns in spring) or None if beyond the horizon
    assert candidate is None or candidate > ref


def test_is_time_in_window_still_works_for_fixed_windows():
    job = {
        "id": 2, "name": "fixed",
        "time_window_enabled": 1,
        "time_window_start": "12:00",
        "time_window_end": "12:00",
        "latitude": None, "longitude": None, "daylight_only": 0,
    }
    noon = datetime(2026, 6, 21, 12, 0, tzinfo=PRAGUE_TZ)
    evening = datetime(2026, 6, 21, 18, 0, tzinfo=PRAGUE_TZ)
    assert is_dt_in_window(job, noon)
    assert not is_dt_in_window(job, evening)
