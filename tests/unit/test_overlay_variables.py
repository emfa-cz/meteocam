"""End-to-end coverage for every declared text-overlay variable."""
import json
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from backend.helpers.template_vars import TEXT_OVERLAY_VARS, WEATHER_OVERLAY_VARS
from backend.services import image_capture, text_overlay
from backend.services.sunsethue import format_forecast
from backend.services.weather import format_current


NOW = datetime(2026, 5, 1, 10, 20, 30, tzinfo=timezone.utc)
SUN_TIMES = (
    datetime(2026, 5, 1, 4, 52, tzinfo=timezone.utc),
    datetime(2026, 5, 1, 20, 15, tzinfo=timezone.utc),
)
RAW_WEATHER = {
    "temperature_2m": 12.3,
    "apparent_temperature": 10.2,
    "relative_humidity_2m": 78,
    "dew_point_2m": 8.1,
    "wind_speed_10m": 15.0,
    "wind_gusts_10m": 28.0,
    "wind_direction_10m": 225,
    "surface_pressure": 1013.0,
    "pressure_msl": 1015.0,
    "cloud_cover": 45,
    "precipitation": 0.2,
    "uv_index": 3.4,
    "visibility": 10000,
    "weather_code": 2,
    "_units": "metric",
}
RAW_SUNSETHUE = {
    "sunrise": {"quality": 0.45, "quality_text": "Fair", "cloud_cover": 0.32},
    "sunset": {"quality": 0.78, "quality_text": "Good", "cloud_cover": 0.20},
}
ALL_NAMES = {name for name, _ in TEXT_OVERLAY_VARS}
ALL_TEMPLATE = " | ".join("{" + name + "}" for name, _ in TEXT_OVERLAY_VARS)


def _assert_complete_variables(variables):
    assert ALL_NAMES <= variables.keys()
    assert variables["gusts"] == "28 km/h"
    assert variables["wind_dir"] == "SW"
    assert variables["temp"] == "12.3°C"
    assert variables["visibility"] == "10.0 km"
    assert variables["cloud_base"] == "525 m"
    assert variables["sunrise_quality"] == "45%"
    assert variables["sunset_quality"] == "78%"
    assert all(variables[name] != "" for name in ALL_NAMES)
    resolved = text_overlay.resolve_template(ALL_TEMPLATE, variables)
    assert "{" not in resolved and "}" not in resolved


def test_metric_weather_variable_set_is_complete():
    variables = format_current(RAW_WEATHER)
    assert set(variables) == set(WEATHER_OVERLAY_VARS)
    assert variables == {
        "temp": "12.3°C",
        "feels_like": "10.2°C",
        "humidity": "78%",
        "dew_point": "8.1°C",
        "wind": "15 km/h",
        "gusts": "28 km/h",
        "wind_dir": "SW",
        "pressure": "1013 hPa",
        "pressure_msl": "1015 hPa",
        "clouds": "45%",
        "cloud_base": "525 m",
        "precip": "0.2 mm",
        "uv": "3.4",
        "visibility": "10.0 km",
        "conditions": "Partly cloudy",
    }


def test_zero_weather_values_are_not_dropped():
    variables = format_current({
        "temperature_2m": 0,
        "apparent_temperature": 0,
        "relative_humidity_2m": 0,
        "dew_point_2m": 0,
        "wind_speed_10m": 0,
        "wind_gusts_10m": 0,
        "wind_direction_10m": 0,
        "surface_pressure": 0,
        "pressure_msl": 0,
        "cloud_cover": 0,
        "precipitation": 0,
        "uv_index": 0,
        "visibility": 0,
        "weather_code": 0,
    })
    assert variables["gusts"] == "0 km/h"
    assert variables["wind_dir"] == "N"
    assert variables["precip"] == "0.0 mm"
    assert variables["cloud_base"] == "0 m"
    assert variables["conditions"] == "Clear"
    assert all(value != "" for value in variables.values())


def test_editor_preview_resolves_every_variable(isolated_db, monkeypatch):
    from backend.database import get_db
    from backend.routers import videos as videos_router
    from backend.services import sun
    from conftest import insert_job

    monkeypatch.setattr(sun, "sunrise_sunset", lambda *args: SUN_TIMES)
    with get_db() as conn:
        job_id = insert_job(conn)
        conn.execute(
            "UPDATE jobs SET latitude = 50.0, longitude = 14.0 WHERE id = ?",
            (job_id,),
        )
        cursor = conn.execute(
            "INSERT INTO captures (job_id, file_path, file_size, captured_at, weather, sunsethue) "
            "VALUES (?, 'frame.jpg', 1, ?, ?, ?)",
            (job_id, NOW.isoformat(), json.dumps(RAW_WEATHER), json.dumps(RAW_SUNSETHUE)),
        )
        capture_id = cursor.lastrowid
        conn.commit()

    context = videos_router._overlay_preview_context(capture_id)
    variables = videos_router._overlay_preview_variables("Weather job", context)
    assert set(variables) == ALL_NAMES
    _assert_complete_variables(variables)


def test_editor_preview_uses_form_location_before_first_capture(monkeypatch):
    from backend.routers import videos as videos_router
    from backend.services import sun, sunsethue, weather

    calls = {}

    def fake_weather(latitude, longitude):
        calls["weather"] = (latitude, longitude)
        return format_current(RAW_WEATHER), None

    def fake_forecast(latitude, longitude, day):
        calls["forecast"] = (latitude, longitude)
        return format_forecast(RAW_SUNSETHUE), None

    monkeypatch.setattr(weather, "get_current_variables", fake_weather)
    monkeypatch.setattr(sunsethue, "get_forecast_variables", fake_forecast)
    monkeypatch.setattr(sun, "sunrise_sunset", lambda *args: SUN_TIMES)

    variables = videos_router._overlay_preview_variables(
        "New job", videos_router._overlay_preview_context(None),
        latitude=50.0, longitude=14.0,
    )

    assert calls == {"weather": (50.0, 14.0), "forecast": (50.0, 14.0)}
    _assert_complete_variables(variables)


def test_snapshot_bake_receives_every_variable(tmp_path, monkeypatch):
    captured = {}

    def fake_bake(path, config, variables, output_path=None):
        captured.update(variables)
        return output_path or path

    monkeypatch.setattr(text_overlay, "bake_overlay_to_file", fake_bake)
    monkeypatch.setattr(image_capture, "sunrise_sunset", lambda *args: SUN_TIMES)
    job = {
        "id": 1,
        "name": "Weather job",
        "latitude": 50.0,
        "longitude": 14.0,
        "auto_build_text_overlay": json.dumps({
            "enabled": True, "target": "snapshots", "text": ALL_TEMPLATE,
        }),
    }

    image_capture._maybe_bake_overlay(
        job, str(tmp_path / "frame.jpg"), NOW, 1,
        format_current(RAW_WEATHER), format_forecast(RAW_SUNSETHUE),
    )
    _assert_complete_variables(captured)


def test_timelapse_renderer_receives_every_variable(captures_base, monkeypatch):
    source = Path(captures_base) / "frame.jpg"
    Image.new("RGB", (32, 24), (10, 20, 30)).save(source)
    captured = {}

    def fake_apply(image, config, variables):
        captured.update(variables)
        return image

    monkeypatch.setattr(text_overlay, "apply_overlay", fake_apply)
    monkeypatch.setattr(text_overlay, "sunrise_sunset", lambda *args: SUN_TIMES)
    capture = {
        2: "frame.jpg",
        4: NOW.isoformat(),
        "weather": json.dumps(RAW_WEATHER),
        "sunsethue": json.dumps(RAW_SUNSETHUE),
    }

    output_dir = Path(captures_base) / "out"
    output_dir.mkdir()
    output = text_overlay.process_frames_with_overlay(
        captures=[capture],
        config={"enabled": True, "text": ALL_TEMPLATE},
        job_name="Weather job",
        temp_dir=str(output_dir),
        total_frames=1,
        job={"latitude": 50.0, "longitude": 14.0},
    )

    assert len(output) == 1
    _assert_complete_variables(captured)


def test_timelapse_sun_tokens_are_empty_without_a_location(captures_base, monkeypatch):
    source = Path(captures_base) / "frame.jpg"
    Image.new("RGB", (32, 24), (10, 20, 30)).save(source)
    captured = {}

    def fake_apply(image, config, variables):
        captured.update(variables)
        return image

    def unexpected_sun_lookup(*args):
        raise AssertionError("sun lookup must not run without a location")

    monkeypatch.setattr(text_overlay, "apply_overlay", fake_apply)
    monkeypatch.setattr(text_overlay, "sunrise_sunset", unexpected_sun_lookup)
    output_dir = Path(captures_base) / "out"
    output_dir.mkdir()

    output = text_overlay.process_frames_with_overlay(
        captures=[{2: "frame.jpg", 4: NOW.isoformat()}],
        config={"enabled": True, "text": "{sunrise}|{sunset}"},
        job_name="No location",
        temp_dir=str(output_dir),
        total_frames=1,
        job={},
    )

    assert len(output) == 1
    assert captured["sunrise"] == ""
    assert captured["sunset"] == ""
    assert text_overlay.resolve_template("{sunrise}|{sunset}", captured) == "|"
