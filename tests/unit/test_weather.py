"""Weather lookups: WMO mapping, variable formatting and cache behaviour."""
import json

from backend.services import weather


class FakeResponse:
    def __init__(self, payload: dict):
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_conditions_text_mapping():
    assert weather.conditions_text(0) == "Clear"
    assert weather.conditions_text(63) == "Rain"
    assert weather.conditions_text(95) == "Thunderstorm"
    assert weather.conditions_text(1234) == "Unknown"
    assert weather.conditions_text(None) == ""


def test_format_current_units_and_missing_values():
    variables = weather.format_current({
        "temperature_2m": 12.34,
        "relative_humidity_2m": 78,
        "wind_speed_10m": 15.4,
        "surface_pressure": 1013.2,
        "weather_code": 2,
    })
    assert variables["temp"] == "12.3°C"
    assert variables["humidity"] == "78%"
    assert variables["wind"] == "15 km/h"
    assert variables["pressure"] == "1013 hPa"
    assert variables["conditions"] == "Partly cloudy"

    empty = weather.format_current({})
    assert all(value == "" for value in empty.values())


def test_format_current_imperial():
    variables = weather.format_current({
        "temperature_2m": 50.0,
        "apparent_temperature": 48.2,
        "relative_humidity_2m": 78,
        "dew_point_2m": 43.0,
        "wind_speed_10m": 9.0,
        "wind_gusts_10m": 17.0,
        "wind_direction_10m": 225,
        "surface_pressure": 1013.2,
        "pressure_msl": 1015.0,
        "cloud_cover": 45,
        "precipitation": 0.04,
        "uv_index": 3.4,
        "visibility": 16093.4,
        "weather_code": 2,
        "_units": "imperial",
    })
    assert variables["temp"] == "50.0°F"
    assert variables["feels_like"] == "48.2°F"
    assert variables["dew_point"] == "43.0°F"
    assert variables["wind"] == "9 mph"
    assert variables["gusts"] == "17 mph"
    assert variables["wind_dir"] == "SW"
    assert variables["pressure"] == "29.92 inHg"
    assert variables["pressure_msl"] == "29.97 inHg"
    assert variables["clouds"] == "45%"
    assert variables["cloud_base"] == "1591 ft"
    assert variables["precip"] == "0.04 in"
    assert variables["uv"] == "3.4"
    assert variables["visibility"] == "10.0 mi"
    assert variables["conditions"] == "Partly cloudy"


def test_cloud_base_estimate_and_missing_values():
    metric = weather.format_current({
        "temperature_2m": 12.3, "dew_point_2m": 8.1, "_units": "metric",
    })
    assert metric["cloud_base"] == "525 m"

    imperial = weather.format_current({
        "temperature_2m": 50.0, "dew_point_2m": 43.0, "_units": "imperial",
    })
    assert imperial["cloud_base"] == "1591 ft"

    assert weather.format_current({"temperature_2m": 12.3})["cloud_base"] == ""
    assert weather.format_current({"dew_point_2m": 8.1})["cloud_base"] == ""
    saturated = weather.format_current({"temperature_2m": 8.0, "dew_point_2m": 9.0})
    assert saturated["cloud_base"] == "0 m"


def test_variables_from_stored_handles_both_shapes():
    raw = {
        "temperature_2m": 9.9, "relative_humidity_2m": 81,
        "wind_speed_10m": 15.4, "surface_pressure": 1013.2,
        # `visibility` exists in raw payloads too — it must not make the raw
        # block look like an already-formatted dict.
        "visibility": 16093.4, "weather_code": 2, "_units": "metric",
    }
    variables = weather.variables_from_stored(raw)
    assert variables["temp"] == "9.9°C"
    assert variables["humidity"] == "81%"
    assert variables["visibility"] == "16.1 km"

    formatted = {"temp": "1.0°C", "humidity": "50%"}
    variables = weather.variables_from_stored(formatted)
    assert variables["temp"] == "1.0°C"
    assert variables["humidity"] == "50%"
    assert variables["wind"] == ""

    # Newer variables must also work when a sparse formatted snapshot has none
    # of the original marker fields (temp/humidity/wind/pressure/conditions).
    variables = weather.variables_from_stored({
        "gusts": "28 km/h", "wind_dir": "SW", "cloud_base": "525 m",
    })
    assert variables["gusts"] == "28 km/h"
    assert variables["wind_dir"] == "SW"
    assert variables["cloud_base"] == "525 m"
    assert variables["temp"] == ""

    # pressure_msl and visibility exist in both raw and formatted payloads.
    variables = weather.variables_from_stored({
        "pressure_msl": "1015 hPa", "visibility": "10.0 km",
    })
    assert variables["pressure_msl"] == "1015 hPa"
    assert variables["visibility"] == "10.0 km"
    variables = weather.variables_from_stored({"pressure_msl": 1015, "visibility": 10000})
    assert variables["pressure_msl"] == "1015 hPa"
    assert variables["visibility"] == "10.0 km"

    assert all(value == "" for value in weather.variables_from_stored(None).values())


def test_get_current_variables_caches_success(monkeypatch):
    calls = []

    def fake_fetch(lat, lon, units):
        calls.append((lat, lon, units))
        return {"temperature_2m": 5.0, "weather_code": 0}

    monkeypatch.setattr(weather, "_fetch_current", fake_fetch)
    weather._cache.clear()

    variables, raw = weather.get_current_variables(50.0755, 14.4378, units="metric")
    assert variables["temp"] == "5.0°C"
    assert json.loads(raw)["temperature_2m"] == 5.0
    assert json.loads(raw)["_units"] == "metric"

    again, raw_again = weather.get_current_variables(50.0755, 14.4378, units="metric")
    assert len(calls) == 1, "second lookup should hit the cache"
    assert again == variables and raw_again == raw


def test_get_current_variables_caches_per_unit_system(monkeypatch):
    calls = []

    def fake_fetch(lat, lon, units):
        calls.append(units)
        return {"temperature_2m": 5.0, "weather_code": 0}

    monkeypatch.setattr(weather, "_fetch_current", fake_fetch)
    weather._cache.clear()

    metric, _ = weather.get_current_variables(1.0, 2.0, units="metric")
    imperial, _ = weather.get_current_variables(1.0, 2.0, units="imperial")
    assert metric["temp"] == "5.0°C"
    assert imperial["temp"] == "5.0°F"
    assert calls == ["metric", "imperial"], "units must be part of the cache key"


def test_get_current_variables_degrades_on_failure(monkeypatch):
    def failing_fetch(lat, lon, units):
        raise RuntimeError("network down")

    monkeypatch.setattr(weather, "_fetch_current", failing_fetch)
    weather._cache.clear()

    variables, raw = weather.get_current_variables(10.0, 20.0, units="metric")
    assert raw is None
    assert all(value == "" for value in variables.values())


def test_units_setting_roundtrip(isolated_db):
    from backend.database import get_db

    weather.set_units("imperial")
    assert weather.get_units() == "imperial"
    with get_db() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = ?", (weather.SETTINGS_KEY,)
        ).fetchone()
    assert row["value"] == "imperial"

    weather.set_units("metric")
    assert weather.get_units() == "metric"


def test_geocode_parses_results(monkeypatch):
    payload = {
        "results": [
            {"name": "Prague", "country": "Czechia", "admin1": "Prague",
             "latitude": 50.0755, "longitude": 14.4378},
            {"name": "Bad", "latitude": "not-a-number"},
        ]
    }
    monkeypatch.setattr(weather, "urlopen", lambda req, timeout: FakeResponse(payload))

    results = weather.geocode("Prague")
    assert len(results) == 1
    assert results[0]["name"] == "Prague"
    assert results[0]["latitude"] == 50.0755
