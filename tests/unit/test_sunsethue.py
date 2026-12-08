"""Sunsethue forecast service: formatting, caching and API-key storage."""
import json
from datetime import timedelta

import pytest

from backend.services import sunsethue


@pytest.fixture(autouse=True)
def _reset_sunsethue_state():
    """The service caches the API key and forecasts in module globals; reset
    them around every test so cases don't leak into each other."""
    def _reset():
        sunsethue._api_key = None
        sunsethue._api_key_at = 0.0
        sunsethue.clear_cache()

    _reset()
    yield
    _reset()


def test_format_forecast_normalizes_quality_and_cloud_cover():
    variables = sunsethue.format_forecast({
        "sunset": {"quality": 0.78, "cloud_cover": 0.2, "quality_text": "Good"},
        "sunrise": {"quality": 0.45, "cloud_cover": 0.32, "quality_text": "Fair"},
    })
    assert variables["sunset_quality"] == "78%"
    assert variables["sunset_quality_text"] == "Good"
    assert variables["sunset_cloud_cover"] == "20%"
    assert variables["sunrise_quality"] == "45%"
    assert variables["sunrise_quality_text"] == "Fair"
    assert variables["sunrise_cloud_cover"] == "32%"


def test_format_forecast_handles_missing_data():
    empty = sunsethue.format_forecast(None)
    assert all(value == "" for value in empty.values())
    assert set(empty) == set(sunsethue.EMPTY_SUNSETHUE_VARS)

    # A present block with absent model fields still yields empty strings.
    partial = sunsethue.format_forecast({"sunset": {"model_data": False}})
    assert partial["sunset_quality"] == ""
    assert partial["sunset_quality_text"] == ""
    assert partial["sunset_cloud_cover"] == ""


def test_get_forecast_variables_without_key(isolated_db):
    variables, raw = sunsethue.get_forecast_variables(50.0, 14.0, "2026-05-01")
    assert raw is None
    assert all(value == "" for value in variables.values())


def test_api_key_round_trip_and_cache_clear(isolated_db):
    sunsethue.set_api_key("  secret-key  ")
    assert sunsethue.get_api_key() == "secret-key"

    # A cached forecast must be dropped when the key changes.
    sunsethue._cache[(50.0, 14.0, "2026-05-01", "sunset")] = (0.0, {"quality": 1})
    sunsethue.set_api_key("another")
    assert sunsethue._cache == {}
    assert sunsethue.get_api_key() == "another"


def test_get_forecast_variables_caches_success(monkeypatch):
    calls = []

    def fake_fetch(lat, lon, date_str, event_type, api_key):
        calls.append(event_type)
        return {"quality": 0.5, "cloud_cover": 0.25, "quality_text": "OK"}

    monkeypatch.setattr(sunsethue, "_fetch_event", fake_fetch)

    variables, raw = sunsethue.get_forecast_variables(50.0, 14.0, "2026-05-01", api_key="k")
    assert variables["sunset_quality"] == "50%"
    assert variables["sunrise_quality_text"] == "OK"
    assert json.loads(raw)["sunset"]["quality"] == 0.5
    assert sorted(calls) == ["sunrise", "sunset"]

    again, raw_again = sunsethue.get_forecast_variables(50.0, 14.0, "2026-05-01", api_key="k")
    assert len(calls) == 2, "second lookup should hit the cache"
    assert again == variables and raw_again == raw


def test_get_forecast_variables_degrades_on_failure(monkeypatch):
    def failing_fetch(*args, **kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(sunsethue, "_fetch_event", failing_fetch)

    variables, raw = sunsethue.get_forecast_variables(10.0, 20.0, "2026-05-01", api_key="k")
    assert raw is None
    assert all(value == "" for value in variables.values())


def test_is_within_horizon():
    today = sunsethue.get_now().date()
    assert sunsethue.is_within_horizon(today)
    assert sunsethue.is_within_horizon(today + timedelta(days=sunsethue.FORECAST_HORIZON_DAYS))
    assert not sunsethue.is_within_horizon(today - timedelta(days=1))
    assert not sunsethue.is_within_horizon(today + timedelta(days=sunsethue.FORECAST_HORIZON_DAYS + 1))
    assert not sunsethue.is_within_horizon("not-a-date")


def test_test_api_key_requires_a_key():
    success, message = sunsethue.test_api_key("")
    assert success is False
    assert "API key" in message


def test_job_uses_sunsethue_detects_templates():
    from backend.services import text_overlay

    def job(text):
        return {"auto_build_text_overlay": json.dumps(
            {"enabled": True, "texts": [{"text": text}]}
        )}

    assert text_overlay.job_uses_sunsethue(job("Sunset {sunset_quality}"))
    assert text_overlay.job_uses_sunsethue(job("{sunrise_quality_text}"))
    assert not text_overlay.job_uses_sunsethue(job("{temp} {conditions}"))
    assert not text_overlay.job_uses_sunsethue({})


def test_stored_sunsethue_round_trip():
    from backend.services import text_overlay

    stored = json.dumps({"sunset": {"quality": 0.5, "quality_text": "Good"}})
    assert text_overlay._stored_sunsethue({"sunsethue": stored}) == {
        "sunset": {"quality": 0.5, "quality_text": "Good"}
    }
    assert text_overlay._stored_sunsethue({"sunsethue": None}) is None
    assert text_overlay._stored_sunsethue({}) is None
    assert text_overlay._stored_sunsethue({"sunsethue": "not json"}) is None

