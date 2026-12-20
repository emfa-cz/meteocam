"""Overlay render targets: config parsing, companion files, snapshot baking."""
import json

from PIL import Image

from backend.helpers.file_helpers import delete_capture_file, overlay_companion_path
from backend.services import text_overlay


def _sample_config(**overrides):
    config = {
        'enabled': True,
        'text': 'hello {job_name}',
        'font_size': 10,
        'background': False,
        'color': '#FF0000',
        'position': 'top-left',
    }
    config.update(overrides)
    return config


def test_job_overlay_config_parsing():
    assert text_overlay.job_overlay_config({}) is None
    assert text_overlay.job_overlay_config({'auto_build_text_overlay': None}) is None
    assert text_overlay.job_overlay_config({'auto_build_text_overlay': 'not json'}) is None
    assert text_overlay.job_overlay_config(
        {'auto_build_text_overlay': '{"enabled": false, "text": "x"}'}
    ) is None
    assert text_overlay.job_overlay_config(
        {'auto_build_text_overlay': '{"enabled": true, "text": "  "}'}
    ) is None

    config = text_overlay.job_overlay_config(
        {'auto_build_text_overlay': '{"enabled": true, "text": "hi"}'}
    )
    assert config == {'enabled': True, 'text': 'hi'}


def test_overlay_target_validation():
    assert text_overlay.overlay_target(None) == 'timelapse'
    assert text_overlay.overlay_target({}) == 'timelapse'
    assert text_overlay.overlay_target({'target': 'bogus'}) == 'timelapse'
    assert text_overlay.overlay_target({'target': 'snapshots'}) == 'snapshots'
    assert text_overlay.overlay_target({'target': 'both'}) == 'both'


def test_overlay_companion_path():
    assert overlay_companion_path('/a/b/img_0001.jpg') == '/a/b/img_0001_overlay.jpg'


def _has_green_pixels(img) -> bool:
    """True when the image contains an opaque green area (the test overlay's
    solid background). Uses tobytes() because getdata() is deprecated in
    newer Pillow versions."""
    data = img.convert('RGB').tobytes()
    return any(
        data[i + 1] > 200 and data[i] < 100 and data[i + 2] < 100
        for i in range(0, len(data), 3)
    )


def test_bake_overlay_writes_separate_copy(tmp_path):
    src = tmp_path / 'img.jpg'
    Image.new('RGB', (64, 48), (10, 20, 30)).save(src)
    original_bytes = src.read_bytes()

    out = tmp_path / 'img_overlay.jpg'
    config = _sample_config(background=True, background_color='#00FF00', background_opacity=1.0)
    result = text_overlay.bake_overlay_to_file(
        str(src), config, {'job_name': 'x'}, output_path=str(out)
    )

    assert result == str(out)
    # The clean capture must not be touched when writing a companion copy.
    assert src.read_bytes() == original_bytes
    with Image.open(out) as baked:
        assert baked.size == (64, 48)
        assert _has_green_pixels(baked), "overlay background was not drawn into the companion file"


def test_bake_overlay_in_place(tmp_path):
    src = tmp_path / 'img.jpg'
    Image.new('RGB', (64, 48), (10, 20, 30)).save(src)

    config = _sample_config(background=True, background_color='#00FF00', background_opacity=1.0)
    result = text_overlay.bake_overlay_to_file(str(src), config, {'job_name': 'x'})

    assert result == str(src)
    with Image.open(src) as baked:
        assert _has_green_pixels(baked), "overlay background was not drawn in place"


def test_bake_overlay_skips_disabled_config(tmp_path):
    src = tmp_path / 'img.jpg'
    Image.new('RGB', (8, 8), (1, 2, 3)).save(src)
    before = src.read_bytes()

    assert text_overlay.bake_overlay_to_file(str(src), None, {}) is None
    assert text_overlay.bake_overlay_to_file(str(src), {'enabled': False, 'text': 'x'}, {}) is None
    assert src.read_bytes() == before


def test_font_size_pixel_math():
    # 0.5% of 320px -> 2px (used to be clamped to a minimum of 8px)
    assert text_overlay._font_size_px(320, 0.5) == 2
    assert text_overlay._font_size_px(1440, 1) == 14
    assert text_overlay._font_size_px(100, 0.1) == 1  # 1px floor
    assert text_overlay._font_size_px(400, 5) == 20


def _bright_rows(out, threshold=180):
    width, height = out.size
    data = out.convert('RGB').tobytes()
    rows = []
    for y in range(height):
        row = data[y * width * 3:(y + 1) * width * 3]
        if any(
            row[i] > threshold and row[i + 1] > threshold and row[i + 2] > threshold
            for i in range(0, len(row), 3)
        ):
            rows.append(y)
    return rows


def test_multiline_text_renders_two_lines():
    img = Image.new('RGB', (400, 300), (20, 20, 20))
    config = {'enabled': True, 'texts': [
        {'text': 'line one\nline two', 'font_size': 10, 'background': False,
         'color': '#FFFFFF', 'x': 2, 'y': 2, 'h_align': 'left', 'v_align': 'top'},
    ]}
    out = text_overlay.apply_overlay(img, config, {})

    rows = _bright_rows(out)
    assert rows, "text should render"
    gaps = [rows[i + 1] - rows[i] for i in range(len(rows) - 1)]
    assert any(gap > 2 for gap in gaps), "two lines must be separated by a blank band"


def test_delete_capture_file_removes_companion(tmp_path):
    src = tmp_path / 'img.jpg'
    Image.new('RGB', (8, 8), (0, 0, 0)).save(src)
    twin = tmp_path / 'img_overlay.jpg'
    Image.new('RGB', (8, 8), (0, 0, 0)).save(twin)

    deleted = []
    delete_capture_file(str(src), lambda p: deleted.append(p))

    assert not src.exists()
    assert not twin.exists()


# ─── Watermark ───

def test_config_is_active_text_or_watermark():
    assert not text_overlay.config_is_active(None)
    assert not text_overlay.config_is_active({'enabled': False, 'text': 'x'})
    assert not text_overlay.config_is_active({'enabled': True, 'text': '  '})
    assert text_overlay.config_is_active({'enabled': True, 'text': 'hi'})
    assert text_overlay.config_is_active(
        {'enabled': True, 'text': '', 'watermark': {'enabled': True}}
    )


def test_job_overlay_config_accepts_watermark_only():
    raw = json.dumps({'enabled': True, 'text': '', 'watermark': {'enabled': True}})
    config = text_overlay.job_overlay_config({'auto_build_text_overlay': raw})
    assert config is not None


def test_render_watermark_marks_the_chosen_corner():
    img = Image.new('RGB', (320, 200), (255, 255, 255))
    result = text_overlay.render_watermark(
        img, {'enabled': True, 'position': 'bottom-right', 'size': 25, 'opacity': 1.0}
    )

    assert result.size == (320, 200)
    w, h = result.size
    data = result.convert('RGB').tobytes()

    def has_ink(x0, x1, y0, y1):
        return any(
            data[(y * w + x) * 3:(y * w + x) * 3 + 3] != b'\xff\xff\xff'
            for y in range(y0, y1) for x in range(x0, x1)
        )

    assert has_ink(w // 2, w, h // 2, h), "bottom-right quadrant should contain the logo"
    assert not has_ink(0, w // 4, 0, h // 4), "top-left quadrant should stay clean"


def test_bake_overlay_with_watermark_only(tmp_path):
    src = tmp_path / 'img.jpg'
    Image.new('RGB', (200, 120), (255, 255, 255)).save(src)

    config = {
        'enabled': True,
        'text': '',
        'watermark': {'enabled': True, 'position': 'top-left', 'size': 20, 'opacity': 0.8},
    }
    result = text_overlay.bake_overlay_to_file(str(src), config, {})

    assert result == str(src)
    with Image.open(src) as baked:
        assert baked.size == (200, 120)


# ─── v2: multiple free-positioned text elements + custom watermark ───

def _pixel_predicate(out, x0, x1, y0, y1, pred):
    w, _ = out.size
    data = out.convert('RGB').tobytes()
    for y in range(y0, y1):
        for x in range(x0, x1):
            i = (y * w + x) * 3
            if pred(data[i], data[i + 1], data[i + 2]):
                return True
    return False


def test_render_multiple_text_elements_at_free_positions():
    img = Image.new('RGB', (400, 300), (20, 20, 20))
    config = {'enabled': True, 'texts': [
        {'text': 'TOP', 'font_size': 10, 'background': False, 'color': '#FF0000',
         'x': 50, 'y': 5, 'h_align': 'center', 'v_align': 'top'},
        {'text': 'BOTTOM', 'font_size': 10, 'background': False, 'color': '#00FF00',
         'x': 50, 'y': 95, 'h_align': 'center', 'v_align': 'bottom'},
    ]}
    out = text_overlay.apply_overlay(img, config, {})
    w, h = out.size

    assert _pixel_predicate(out, 0, w, 0, h // 3, lambda r, g, b: r > 180 and g < 80)
    assert _pixel_predicate(out, 0, w, 2 * h // 3, h, lambda r, g, b: g > 180 and r < 80)


def test_legacy_grid_config_renders_in_the_same_corner():
    img = Image.new('RGB', (320, 200), (255, 255, 255))
    config = {
        'enabled': True, 'text': 'hello', 'font_size': 12, 'position': 'bottom-left',
        'color': '#000000', 'background': True,
        'background_color': '#00FF00', 'background_opacity': 1.0,
    }
    out = text_overlay.render_overlay(img, config, {})
    w, h = out.size

    assert _pixel_predicate(out, 0, w // 2, h // 2, h, lambda r, g, b: g > 180 and r < 80)
    assert not _pixel_predicate(out, w // 2, w, 0, h // 2, lambda r, g, b: g > 180 and r < 80)


def test_watermark_free_position_center():
    img = Image.new('RGB', (400, 300), (255, 255, 255))
    wm = {'enabled': True, 'size': 25, 'opacity': 1.0,
          'x': 50, 'y': 50, 'h_align': 'center', 'v_align': 'middle'}
    out = text_overlay.render_watermark(img, wm)

    assert _pixel_predicate(out, 100, 300, 75, 225, lambda r, g, b: (r, g, b) != (255, 255, 255))


def test_custom_watermark_loading(tmp_path, monkeypatch):
    from backend import config as backend_config
    monkeypatch.setattr(backend_config, 'DATA_DIR', tmp_path)
    wm_dir = tmp_path / 'watermarks'
    wm_dir.mkdir()
    Image.new('RGBA', (60, 20), (255, 0, 0, 255)).save(wm_dir / 'abc123.png')
    text_overlay._custom_watermark_cache.clear()

    loaded = text_overlay._load_custom_watermark('abc123.png')
    assert loaded is not None and loaded.size == (60, 20)

    assert text_overlay._load_custom_watermark('../evil.png') is None
    assert text_overlay._load_custom_watermark('..\\evil.png') is None
    assert text_overlay._load_custom_watermark('') is None
    text_overlay._custom_watermark_cache.clear()


# ─── WYSIWYG element previews (overlay editor) ───

def test_element_preview_empty_text_returns_none():
    assert text_overlay.render_text_element_preview({'text': '   '}, {}, 200) is None
    assert text_overlay.render_text_element_preview({}, {}, 200) is None


def test_element_preview_layer_size_follows_the_nominal_box():
    from PIL import ImageDraw

    font_px = text_overlay._font_size_px(1440, 2)
    font = text_overlay._load_font('DejaVu Sans', font_px, False)
    measure = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
    tw, th, _, _ = text_overlay._get_text_bbox(measure, 'abc def', font)
    pad = max(int(font_px * 0.2), 2)

    layer = text_overlay.render_text_element_preview(
        {'text': 'abc def', 'font_size': 2}, {}, 1440)

    # One pixel larger than the nominal box: PIL rectangles include their end
    # coordinate, which is what the historical bake drew.
    assert layer is not None
    assert layer.size == (tw + 2 * pad + 1, th + 2 * pad + 1)


def test_element_preview_pastes_identically_to_the_bake():
    """The editor positions the preview layer exactly like the renderer does:
    pasting it at _box_position must reproduce apply_overlay's pixels."""
    img = Image.new('RGB', (320, 240), (30, 60, 100))
    element = {
        'text': 'hello {job_name}', 'font_size': 6, 'background': True,
        'background_color': '#00FF00', 'background_opacity': 1.0,
        'color': '#FF0000',
        'x': 2, 'y': 98, 'h_align': 'left', 'v_align': 'bottom',
    }
    layer = text_overlay.render_text_element_preview(element, {'job_name': 'job'}, img.height)
    assert layer is not None

    baked = text_overlay.apply_overlay(
        img.copy(), {'enabled': True, 'texts': [element]}, {'job_name': 'job'})

    x, y = text_overlay._box_position(2, 98, 'left', 'bottom', img.size,
                                      (layer.width - 1, layer.height - 1))
    overlay = Image.new('RGBA', img.size, (0, 0, 0, 0))
    overlay.paste(layer, (x, y))
    rebuilt = Image.alpha_composite(img.convert('RGBA'), overlay)

    assert rebuilt.tobytes() == baked.convert('RGBA').tobytes()


def test_fixed_box_width_is_stable_as_text_changes():
    """Dynamic variables changing length must not resize the box."""
    base = {
        'font_size': 5, 'background': True, 'box_width': 20,
        'text_align': 'center', 'x': 98, 'y': 98,
        'h_align': 'right', 'v_align': 'bottom',
    }
    short = text_overlay.render_text_element_preview(
        {**base, 'text': 'NW'}, {}, 300, image_width=400)
    long = text_overlay.render_text_element_preview(
        {**base, 'text': 'NNW'}, {}, 300, image_width=400)

    assert short is not None and long is not None
    assert short.width == long.width == int(round(400 * 0.20)) + 1

    # Auto width keeps the historical fit-to-text behavior.
    auto = {k: v for k, v in base.items() if k != 'box_width'}
    auto_short = text_overlay.render_text_element_preview(
        {**auto, 'text': 'NW'}, {}, 300, image_width=400)
    auto_long = text_overlay.render_text_element_preview(
        {**auto, 'text': 'NNW'}, {}, 300, image_width=400)
    assert auto_long.width > auto_short.width


def test_box_width_parsing():
    assert text_overlay._box_width_pct({}) is None
    assert text_overlay._box_width_pct({'box_width': None}) is None
    assert text_overlay._box_width_pct({'box_width': 0}) is None
    assert text_overlay._box_width_pct({'box_width': -3}) is None
    assert text_overlay._box_width_pct({'box_width': 'abc'}) is None
    assert text_overlay._box_width_pct({'box_width': True}) is None
    assert text_overlay._box_width_pct({'box_width': 25}) == 25.0
    assert text_overlay._box_width_pct({'box_width': 500}) == 100.0
    assert text_overlay._box_width_pct({'box_width': 0.1}) == 1.0


def test_fixed_box_text_alignment():
    box_w = int(round(400 * 0.40))
    base = {
        'text': 'X', 'font_size': 10, 'background': False,
        'color': '#FFFFFF', 'box_width': 40,
    }
    layers = {
        align: text_overlay.render_text_element_preview(
            {**base, 'text_align': align}, {}, 300, image_width=400)
        for align in ('left', 'center', 'right')
    }
    boxes = {align: layer.getbbox() for align, layer in layers.items()}
    pad = max(int(text_overlay._font_size_px(300, 10) * 0.2), 2)

    assert boxes['left'][0] <= pad + 3
    assert boxes['right'][2] >= box_w - pad - 3
    center_mid = (boxes['center'][0] + boxes['center'][2]) / 2
    assert abs(center_mid - box_w / 2) <= 2
    assert boxes['left'][0] < boxes['center'][0] < boxes['right'][0]


def test_fixed_box_shrinks_font_to_fit():
    long_text = 'W' * 40
    auto = text_overlay.render_text_element_preview(
        {'text': long_text, 'font_size': 10, 'background': False}, {}, 300,
        image_width=400)
    fixed = text_overlay.render_text_element_preview(
        {'text': long_text, 'font_size': 10, 'background': False,
         'box_width': 30}, {}, 300, image_width=400)

    box_w = int(round(400 * 0.30))
    assert fixed.width == box_w + 1
    # The font shrank, so the layer is much shorter than the auto-width one
    # and all ink stays inside the fixed box.
    assert fixed.height < auto.height
    ink = fixed.getbbox()
    assert ink is not None
    assert ink[2] - ink[0] <= box_w - 4


def test_fixed_box_preview_pastes_identically_to_the_bake():
    img = Image.new('RGB', (320, 240), (30, 60, 100))
    element = {
        'text': 'NNW 12 km/h', 'font_size': 6, 'background': True,
        'background_color': '#00FF00', 'background_opacity': 1.0,
        'color': '#FF0000', 'box_width': 35, 'text_align': 'right',
        'x': 98, 'y': 98, 'h_align': 'right', 'v_align': 'bottom',
    }
    layer = text_overlay.render_text_element_preview(
        element, {}, img.height, img.width)
    assert layer is not None
    assert layer.width == int(round(img.width * 0.35)) + 1

    baked = text_overlay.apply_overlay(
        img.copy(), {'enabled': True, 'texts': [element]}, {})

    x, y = text_overlay._box_position(98, 98, 'right', 'bottom', img.size,
                                      (layer.width - 1, layer.height - 1))
    overlay = Image.new('RGBA', img.size, (0, 0, 0, 0))
    overlay.paste(layer, (x, y))
    rebuilt = Image.alpha_composite(img.convert('RGBA'), overlay)

    assert rebuilt.tobytes() == baked.convert('RGBA').tobytes()


# ─── Overlay preview context (the editor's sample variables) ───

def test_overlay_preview_context_without_capture():
    from backend.routers.videos import _overlay_preview_context

    assert _overlay_preview_context(None) == {
        'file_path': None, 'weather': None, 'sunsethue': None,
        'captured_at': None, 'latitude': None, 'longitude': None,
        'frame_number': None,
    }


def test_overlay_preview_variables_follow_the_capture(isolated_db, monkeypatch):
    from backend.database import get_db
    from backend.routers import videos as videos_router
    from backend.services import weather

    from conftest import insert_job

    monkeypatch.setenv('TZ', 'UTC')

    with get_db() as conn:
        job_id = insert_job(conn)
        conn.execute(
            "UPDATE jobs SET latitude = 50.0, longitude = 14.0 WHERE id = ?",
            (job_id,),
        )
        conn.execute(
            "INSERT INTO captures (job_id, file_path, file_size, captured_at, weather) "
            "VALUES (?, 'a.jpg', 1, '2026-05-01T10:20:30+00:00', ?)",
            (job_id, json.dumps({
                # Raw Open-Meteo `current` payload, as the capture service stores it
                'temperature_2m': 9.9, 'relative_humidity_2m': 81,
                'wind_speed_10m': 15.4, 'surface_pressure': 1013.2, 'weather_code': 2,
            })),
        )
        conn.execute(
            "INSERT INTO captures (job_id, file_path, file_size, captured_at) "
            "VALUES (?, 'b.jpg', 1, '2026-05-01T10:25:30+00:00')",
            (job_id,),
        )
        conn.commit()
        second_id = conn.execute(
            "SELECT id FROM captures WHERE file_path = 'b.jpg'"
        ).fetchone()['id']
        first_id = conn.execute(
            "SELECT id FROM captures WHERE file_path = 'a.jpg'"
        ).fetchone()['id']

    # The live-weather fallback must not run in tests; block the network path.
    def _no_network(*args, **kwargs):
        raise AssertionError('live weather must not be fetched')

    monkeypatch.setattr(weather, 'get_current_variables', _no_network)

    # First capture: stored weather is used and the frame number counts it.
    ctx = videos_router._overlay_preview_context(first_id)
    assert ctx['frame_number'] == 1
    variables = videos_router._overlay_preview_variables('job x', ctx)
    assert variables['job_name'] == 'job x'
    assert variables['date'] == '2026-05-01'
    assert variables['time'] == '10:20:30'
    assert variables['frame'] == '1'
    assert variables['temp'] == '9.9°C'
    assert variables['humidity'] == '81%'
    assert variables['wind'] == '15 km/h'
    assert variables['pressure'] == '1013 hPa'
    assert variables['conditions'] == 'Partly cloudy'
    assert variables['sunrise'] and variables['sunset']

    # Second capture: date/time come from *its* timestamp, no stored weather.
    ctx = videos_router._overlay_preview_context(second_id)
    assert ctx['frame_number'] == 2
    variables = videos_router._overlay_preview_variables('job x', ctx)
    assert variables['time'] == '10:25:30'
    assert variables['frame'] == '2'
    assert variables['total_frames'] == '2'
    assert variables['temp'] == ''

    # Unknown capture ids report not-found instead of fabricating a preview.
    import pytest
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        videos_router._overlay_preview_context(10 ** 9)
    assert exc.value.status_code == 404
