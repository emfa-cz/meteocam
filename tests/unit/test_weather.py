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


def test_get_current_variables_caches_success(monkeypatch):
    calls = []

    def fake_fetch(lat, lon):
        calls.append((lat, lon))
        return {"temperature_2m": 5.0, "weather_code": 0}

    monkeypatch.setattr(weather, "_fetch_current", fake_fetch)
    weather._cache.clear()

    variables, raw = weather.get_current_variables(50.0755, 14.4378)
    assert variables["temp"] == "5.0°C"
    assert json.loads(raw)["temperature_2m"] == 5.0

    again, raw_again = weather.get_current_variables(50.0755, 14.4378)
    assert len(calls) == 1, "second lookup should hit the cache"
    assert again == variables and raw_again == raw


def test_get_current_variables_degrades_on_failure(monkeypatch):
    def failing_fetch(lat, lon):
        raise RuntimeError("network down")

    monkeypatch.setattr(weather, "_fetch_current", failing_fetch)
    weather._cache.clear()

    variables, raw = weather.get_current_variables(10.0, 20.0)
    assert raw is None
    assert all(value == "" for value in variables.values())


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
