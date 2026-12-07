"""Overlay render targets: config parsing, companion files, snapshot baking."""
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


def test_delete_capture_file_removes_companion(tmp_path):
    src = tmp_path / 'img.jpg'
    Image.new('RGB', (8, 8), (0, 0, 0)).save(src)
    twin = tmp_path / 'img_overlay.jpg'
    Image.new('RGB', (8, 8), (0, 0, 0)).save(twin)

    deleted = []
    delete_capture_file(str(src), lambda p: deleted.append(p))

    assert not src.exists()
    assert not twin.exists()
