"""
Text overlay service — renders text overlays on timelapse frames using PIL.
Supports per-frame dynamic variables and 9-position grid placement.
"""
import os
import re
import json
import logging
from typing import Dict, Any, Optional, Tuple
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

from .. import config
from ..helpers.template_vars import (
    TEXT_OVERLAY_VARS, DYNAMIC_OVERLAY_VARS,
    WEATHER_OVERLAY_VARS, SUN_OVERLAY_VARS, SUNSETHUE_OVERLAY_VARS,
    build_datetime_vars, empty_datetime_vars,
)
from .sun import sunrise_sunset
from .sunsethue import format_forecast
from .weather import variables_from_stored

logger = logging.getLogger(__name__)

# Font search paths inside the Docker container and local dev.
# The bundled fonts directory (copied from the same TTFs used in the container)
# is checked FIRST so local dev and Docker always use identical glyphs.
import os
_BUNDLED_FONTS = os.path.join(os.path.dirname(__file__), '..', '..', 'frontend', 'static', 'fonts')
FONT_DIRS = [
    os.path.normpath(_BUNDLED_FONTS),
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/truetype/liberation",
    "/usr/share/fonts/truetype",
    "/usr/share/fonts",
]

# Map of display name → (filename, bold_filename)
FONT_MAP = {
    "DejaVu Sans": ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"),
    "DejaVu Sans Mono": ("DejaVuSansMono.ttf", "DejaVuSansMono-Bold.ttf"),
    "DejaVu Serif": ("DejaVuSerif.ttf", "DejaVuSerif-Bold.ttf"),
    "Liberation Sans": ("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf"),
    "Liberation Mono": ("LiberationMono-Regular.ttf", "LiberationMono-Bold.ttf"),
    "Liberation Serif": ("LiberationSerif-Regular.ttf", "LiberationSerif-Bold.ttf"),
}

# 9-position grid padding (percentage of image dimension)
PADDING_PERCENT = 0.02

# Where the overlay is rendered. Stored inside the job's
# `auto_build_text_overlay` JSON as "target"; a missing/unknown value means
# "timelapse", the historical behavior (burn during the video build only).
OVERLAY_TARGETS = ('timelapse', 'snapshots', 'both')

# Watermark defaults (part of the overlay config JSON, key "watermark").
# "image" is a filename under data/watermarks/ (user upload); None = bundled logo.
WATERMARK_DEFAULTS = {
    'enabled': False,
    'image': None,
    'position': 'bottom-right',
    'size': 8,          # logo width as % of image width
    'opacity': 0.7,     # 0..1
}


def config_is_active(config) -> bool:
    """True when the config would actually draw something — at least one text
    element with content, or an enabled logo watermark."""
    if not isinstance(config, dict) or not config.get('enabled'):
        return False
    if any(str(el.get('text') or '').strip() for el in _text_elements(config)):
        return True
    return bool((config.get('watermark') or {}).get('enabled'))


def job_overlay_config(job: dict) -> Optional[Dict[str, Any]]:
    """Return a job's active overlay config, or None.

    `auto_build_text_overlay` is stored as a JSON string on the job row.
    """
    raw = job.get('auto_build_text_overlay')
    if not raw:
        return None
    try:
        config = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return None
    return config if config_is_active(config) else None


def overlay_target(config: Optional[Dict[str, Any]]) -> str:
    """Where the overlay should be rendered; defaults to 'timelapse'."""
    if not config:
        return 'timelapse'
    target = config.get('target')
    return target if target in OVERLAY_TARGETS else 'timelapse'


def config_uses_sunsethue(config: Optional[Dict[str, Any]]) -> bool:
    """True when any text element references a Sunsethue variable.

    Used to skip the API lookup (and its credits) for jobs whose overlay never
    shows Sunsethue data."""
    if not isinstance(config, dict):
        return False
    return any(
        _has_any_var(str(el.get('text') or ''), SUNSETHUE_OVERLAY_VARS)
        for el in _text_elements(config)
    )


def job_uses_sunsethue(job: dict) -> bool:
    """True when the job's overlay references any Sunsethue variable."""
    return config_uses_sunsethue(job_overlay_config(job))


# ─── Watermark ───

_watermark_logo: Optional[Image.Image] = None
_watermark_logo_loaded = False


def _logo_path() -> str:
    """The bundled logo (also the PWA icon source), resolved from this file."""
    return os.path.normpath(os.path.join(
        os.path.dirname(__file__), '..', '..',
        'frontend', 'static', 'img', 'logo.png',
    ))


def _load_logo() -> Optional[Image.Image]:
    global _watermark_logo, _watermark_logo_loaded
    if not _watermark_logo_loaded:
        try:
            _watermark_logo = Image.open(_logo_path()).convert('RGBA')
        except Exception as e:
            logger.warning(f"Watermark logo not available: {e}")
            _watermark_logo = None
        _watermark_logo_loaded = True
    return _watermark_logo


_custom_watermark_cache: Dict[str, Optional[Image.Image]] = {}


def _load_custom_watermark(filename: str) -> Optional[Image.Image]:
    """Load a watermark image uploaded by the user (data/watermarks/<name>).

    Filenames are validated to plain, traversal-safe names; anything odd is
    rejected and the bundled logo is used instead."""
    if not filename or not re.match(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$', filename):
        return None
    if filename in _custom_watermark_cache:
        return _custom_watermark_cache[filename]
    image = None
    try:
        path = os.path.join(str(config.DATA_DIR), 'watermarks', filename)
        image = Image.open(path).convert('RGBA')
    except Exception as e:
        logger.warning(f"Custom watermark '{filename}' not usable: {e}")
    _custom_watermark_cache[filename] = image
    return image


def render_watermark(image: Image.Image, watermark: Optional[Dict[str, Any]]) -> Image.Image:
    """Paste the watermark image onto an image per the watermark settings.

    Uses the user's uploaded image when one is configured, else the bundled
    Meteocam logo."""
    wm = {**WATERMARK_DEFAULTS, **(watermark or {})}
    if not wm.get('enabled'):
        return image

    logo = None
    if wm.get('image'):
        logo = _load_custom_watermark(str(wm['image']))
    if logo is None:
        logo = _load_logo()
    if logo is None:
        return image

    try:
        size_pct = max(2.0, min(60.0, float(wm.get('size') or 8)))
        opacity = max(0.0, min(1.0, float(wm.get('opacity', 0.7))))
    except (TypeError, ValueError):
        size_pct, opacity = WATERMARK_DEFAULTS['size'], WATERMARK_DEFAULTS['opacity']

    target_w = max(1, int(image.width * size_pct / 100.0))
    target_h = max(1, round(logo.height * target_w / logo.width))
    scaled = logo.resize((target_w, target_h), Image.LANCZOS)
    if opacity < 1.0:
        alpha = scaled.getchannel('A').point(lambda a: int(a * opacity))
        scaled.putalpha(alpha)

    if image.mode != 'RGBA':
        image = image.convert('RGBA')

    x_pct, y_pct, h_align, v_align = _element_geometry(wm)
    x, y = _box_position(x_pct, y_pct, h_align, v_align, image.size, scaled.size)

    layer = Image.new('RGBA', image.size, (0, 0, 0, 0))
    layer.paste(scaled, (x, y), scaled)
    return Image.alpha_composite(image, layer)


def apply_overlay(
    image: Image.Image,
    config: Dict[str, Any],
    variables: Optional[Dict[str, str]] = None,
) -> Image.Image:
    """Render everything an overlay config contains — text and/or watermark."""
    if not config or not config.get('enabled'):
        return image
    result = render_overlay(image, config, variables)
    if (config.get('watermark') or {}).get('enabled'):
        result = render_watermark(result, config.get('watermark'))
    return result


def bake_overlay_to_file(
    image_path: str,
    config: Dict[str, Any],
    variables: Optional[Dict[str, str]] = None,
    output_path: Optional[str] = None,
) -> Optional[str]:
    """Render the overlay onto an image file and save the result as JPEG.

    Used to burn the overlay into snapshots at capture time. Writes back to
    `image_path` when `output_path` is None; otherwise writes the overlaid
    copy to `output_path` and leaves the original untouched. Returns the
    saved path, or None when the overlay config is inactive.
    """
    if not config_is_active(config):
        return None

    out_path = output_path or image_path
    with Image.open(image_path) as img:
        result = apply_overlay(img, config, variables)

    if result.mode == 'RGBA':
        bg = Image.new('RGB', result.size, (0, 0, 0))
        bg.paste(result, mask=result.split()[3])
        result = bg
    result.save(out_path, format='JPEG', quality=95)
    return out_path


def get_available_fonts() -> list[dict]:
    """Return list of available fonts with their display names."""
    fonts = []
    for name, (regular, bold) in FONT_MAP.items():
        path = _find_font(regular)
        if path:
            fonts.append({
                "name": name,
                "has_bold": _find_font(bold) is not None,
            })
    return fonts


def _find_font(filename: str) -> Optional[str]:
    """Find a font file by filename across search paths."""
    for d in FONT_DIRS:
        path = os.path.join(d, filename)
        if os.path.isfile(path):
            return path
    return None


def _load_font(font_name: str, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    """Load a PIL font by display name and size."""
    entry = FONT_MAP.get(font_name)
    if entry:
        filename = entry[1] if bold else entry[0]
        path = _find_font(filename)
        if not path and bold:
            path = _find_font(entry[0])
        if path:
            return ImageFont.truetype(path, size)
    # Fallback to default
    try:
        return ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", size)
    except Exception:
        return ImageFont.load_default()


def _hex_to_rgba(hex_color: str, opacity: float = 1.0) -> Tuple[int, int, int, int]:
    """Convert hex color string to RGBA tuple."""
    hex_color = hex_color.lstrip('#')
    if len(hex_color) == 6:
        r, g, b = int(hex_color[0:2], 16), int(hex_color[2:4], 16), int(hex_color[4:6], 16)
    elif len(hex_color) == 8:
        r, g, b = int(hex_color[0:2], 16), int(hex_color[2:4], 16), int(hex_color[4:6], 16)
        opacity = int(hex_color[6:8], 16) / 255.0
    else:
        r, g, b = 255, 255, 255
    return (r, g, b, int(opacity * 255))


def resolve_template(text: str, variables: Dict[str, str]) -> str:
    """Resolve template variables in text.

    Supported variables are defined in helpers.template_vars.TEXT_OVERLAY_VARS.
    """
    try:
        return text.format(**variables)
    except (KeyError, IndexError, ValueError):
        # If template has unknown vars, do partial replacement
        result = text
        for key, val in variables.items():
            result = result.replace('{' + key + '}', str(val))
        return result


# Legacy 9-position grid → free-position defaults (percent + alignment). The
# percentages are chosen so grid names render exactly as they always did.
_PAD_PCT = PADDING_PERCENT * 100.0


def _grid_position(position: str) -> Tuple[float, float, str, str]:
    """(x%, y%, h_align, v_align) for a legacy 9-position name."""
    vertical, _, horizontal = (position or 'bottom-left').partition('-')
    horizontal = horizontal or 'left'
    x = {'left': _PAD_PCT, 'center': 50.0, 'right': 100.0 - _PAD_PCT}.get(horizontal, _PAD_PCT)
    y = {'top': _PAD_PCT, 'middle': 50.0, 'bottom': 100.0 - _PAD_PCT}.get(vertical, 100.0 - _PAD_PCT)
    return (
        x, y,
        horizontal if horizontal in ('left', 'center', 'right') else 'left',
        vertical if vertical in ('top', 'middle', 'bottom') else 'bottom',
    )


def _element_geometry(element: Dict[str, Any]) -> Tuple[float, float, str, str]:
    """Free-position of an element (x%, y% + alignments); any missing piece
    falls back to the element's legacy grid name."""
    x, y = element.get('x'), element.get('y')
    h, v = element.get('h_align'), element.get('v_align')
    if x is None or y is None or h not in ('left', 'center', 'right') or v not in ('top', 'middle', 'bottom'):
        gx, gy, gh, gv = _grid_position(str(element.get('position') or 'bottom-left'))
        x = gx if x is None else x
        y = gy if y is None else y
        h = gh if h not in ('left', 'center', 'right') else h
        v = gv if v not in ('top', 'middle', 'bottom') else v
    try:
        return float(x), float(y), h, v
    except (TypeError, ValueError):
        gx, gy, gh, gv = _grid_position('bottom-left')
        return gx, gy, gh, gv


def _box_position(x: float, y: float, h_align: str, v_align: str,
                  image_size: Tuple[int, int], box_size: Tuple[int, int]) -> Tuple[int, int]:
    """Pixel top-left for a box placed at (x%, y%) with an alignment anchor,
    clamped so the box always stays inside the image."""
    img_w, img_h = image_size
    box_w, box_h = box_size
    px = img_w * x / 100.0
    if h_align == 'center':
        px -= box_w / 2.0
    elif h_align == 'right':
        px -= box_w
    py = img_h * y / 100.0
    if v_align == 'middle':
        py -= box_h / 2.0
    elif v_align == 'bottom':
        py -= box_h
    px = max(0, min(px, img_w - box_w)) if img_w > box_w else 0
    py = max(0, min(py, img_h - box_h)) if img_h > box_h else 0
    return int(round(px)), int(round(py))


def _text_elements(config: Dict[str, Any]) -> list:
    """The text element list for a config — the current `texts` array, or the
    legacy single `text` + `position` pair converted to one element."""
    texts = config.get('texts')
    if isinstance(texts, list) and texts:
        return [el for el in texts if isinstance(el, dict)]
    if str(config.get('text') or '').strip():
        return [{
            'text': config['text'],
            'font': config.get('font', 'DejaVu Sans'),
            'font_size': config.get('font_size', 5),
            'bold': config.get('bold', False),
            'color': config.get('color', '#FFFFFF'),
            'color_opacity': config.get('color_opacity', 1.0),
            'background': config.get('background', True),
            'background_color': config.get('background_color', '#000000'),
            'background_opacity': config.get('background_opacity', 0.5),
            'position': config.get('position', 'bottom-left'),
        }]
    return []


def _get_text_bbox(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> Tuple[int, int, int, int]:
    """Get bounding box of rendered text. Returns (width, height, x_offset, y_offset)."""
    bbox = draw.multiline_textbbox((0, 0), text, font=font)
    return (bbox[2] - bbox[0], bbox[3] - bbox[1], bbox[0], bbox[1])


def _font_size_px(image_height: int, font_size_pct: float) -> int:
    """Pixel font size for a percentage of image height.

    Decimals are allowed and only a 1px floor applies, so WYSIWYG previews and
    rendered output agree at very small sizes."""
    return max(1, round(image_height * font_size_pct / 100.0))


# Fixed-width text boxes (per element, `box_width` = % of image width).
_BOX_WIDTH_MIN = 1.0
_BOX_WIDTH_MAX = 100.0
_TEXT_ALIGNS = ('left', 'center', 'right')


def _box_width_pct(element: Dict[str, Any]) -> Optional[float]:
    """Fixed box width as a percentage of image width, or None for auto.

    A fixed-width box keeps its horizontal geometry — and therefore its
    on-image position for any anchor — identical across frames even when the
    text changes length (e.g. {wind_dir} going from NW to NNW). Missing,
    non-positive or unparseable values keep the historical fit-to-text box.
    """
    raw = element.get('box_width')
    if raw is None or raw == '' or isinstance(raw, bool):
        return None
    try:
        pct = float(raw)
    except (TypeError, ValueError):
        return None
    if pct <= 0:
        return None
    return max(_BOX_WIDTH_MIN, min(_BOX_WIDTH_MAX, pct))


def _text_align(element: Dict[str, Any]) -> str:
    """Horizontal text alignment inside a fixed-width box (default center)."""
    align = element.get('text_align')
    return align if align in _TEXT_ALIGNS else 'center'


def _fit_font_to_width(text: str, font_name: str, bold: bool,
                       font_size_px: int, max_text_width: int
                       ) -> Tuple[ImageFont.FreeTypeFont, int, int, int]:
    """Largest font <= font_size_px whose widest line fits max_text_width.

    Returns (font, size_px, text_w, text_h). Proportional steps converge in a
    few iterations; the size never drops below 1px.
    """
    size = max(1, int(font_size_px))
    measure = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
    while True:
        font = _load_font(font_name, size, bold)
        text_w, text_h, _, _ = _get_text_bbox(measure, text, font)
        if text_w <= max_text_width or text_w <= 0 or size <= 1:
            return font, size, text_w, text_h
        next_size = max(1, min(size - 1, int(size * max_text_width / text_w)))
        size = next_size


def render_text_element_preview(
    element: Dict[str, Any],
    variables: Optional[Dict[str, str]],
    image_height: int,
    image_width: Optional[int] = None,
) -> Optional[Image.Image]:
    """Render one text element on a transparent RGBA layer.

    The layer contains exactly the element's background box and text, drawn by
    the same code that burns overlays into captures. The WYSIWYG editor fetches
    this layer as a PNG and only has to position/scale it, so browser font
    substitution and CSS line metrics can never make the preview diverge from
    the rendered output. Returns None for an empty text element.

    A fixed-width element (`box_width`, % of image width) renders a box whose
    width does not depend on the text, and shrinks the font if a value is too
    long to fit, so changing variables never move or stretch the box. When
    `image_width` is omitted the box is sized against `image_height`.
    """
    text = str(element.get('text') or '')
    if variables:
        text = resolve_template(text, variables)
    if not text.strip():
        return None

    font_name = element.get('font', 'DejaVu Sans')
    try:
        font_size_pct = float(element.get('font_size', 5) or 5)
    except (TypeError, ValueError):
        font_size_pct = 5.0
    bold = bool(element.get('bold', False))
    color = element.get('color', '#FFFFFF')
    color_opacity = element.get('color_opacity', 1.0)
    bg_enabled = element.get('background', True)
    bg_color = element.get('background_color', '#000000')
    bg_opacity = element.get('background_opacity', 0.5)

    # Convert percentage to pixels based on the target image height, exactly
    # like the real renderer does.
    font_size_px = _font_size_px(int(image_height), font_size_pct)
    box_width_pct = _box_width_pct(element)

    if box_width_pct is None:
        font = _load_font(font_name, font_size_px, bold)
        # Measure with a throwaway draw context; only the font matters.
        measure = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
        text_w, text_h, _, _ = _get_text_bbox(measure, text, font)
        bg_pad = max(int(font_size_px * 0.2), 2)
        box_w = max(1, int(round(text_w)) + bg_pad * 2)
        box_h = max(1, int(round(text_h)) + bg_pad * 2)
        text_align = 'center'
    else:
        # Fixed width from the image, never from the text: the box geometry
        # stays put while its content changes. Shrink the font to fit the
        # inner width so long values can't spill out of the box either.
        base_width = int(image_width) if image_width and int(image_width) > 0 else int(image_height)
        box_w = max(1, int(round(base_width * box_width_pct / 100.0)))
        bg_pad = max(int(font_size_px * 0.2), 2)
        avail_w = max(1, box_w - bg_pad * 2)
        font, font_size_px, text_w, text_h = _fit_font_to_width(
            text, font_name, bold, font_size_px, avail_w,
        )
        bg_pad = max(int(font_size_px * 0.2), 2)
        box_h = max(1, int(round(text_h)) + bg_pad * 2)
        text_align = _text_align(element)

    # PIL's rounded_rectangle includes the end coordinate, so the historical
    # bake ([x, y, x + box_w, y + box_h]) covered box_w + 1 pixels. The layer
    # reproduces exactly that: a one-pixel-larger canvas pasted at the same
    # top-left, which keeps burned captures byte-identical.
    layer = Image.new('RGBA', (box_w + 1, box_h + 1), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)

    if bg_enabled:
        draw.rounded_rectangle(
            [0, 0, box_w, box_h],
            radius=int(font_size_px * 0.15),
            fill=_hex_to_rgba(bg_color, bg_opacity),
        )

    # Draw text inside the background box using anchor, matching
    # _draw_text_element's historical placement for auto-width boxes.
    fill = _hex_to_rgba(color, color_opacity)
    if box_width_pct is not None and text_align == 'left':
        draw.multiline_text((bg_pad, box_h / 2), text, font=font, fill=fill, anchor='lm')
    elif box_width_pct is not None and text_align == 'right':
        draw.multiline_text((box_w - bg_pad, box_h / 2), text, font=font, fill=fill, anchor='rm')
    else:
        draw.multiline_text((box_w / 2, box_h / 2), text, font=font, fill=fill, anchor='mm')
    return layer


def _draw_text_element(image: Image.Image, element: Dict[str, Any],
                       variables: Optional[Dict[str, str]]) -> Image.Image:
    """Draw one text element (single line box, free position) onto an image."""
    layer = render_text_element_preview(element, variables, image.height, image.width)
    if layer is None:
        return image

    # Work on RGBA copy for transparency support
    if image.mode != 'RGBA':
        image = image.convert('RGBA')

    # Positioning uses the nominal box size; the layer carries one extra pixel
    # for the inclusive end coordinate (see render_text_element_preview).
    box_size = (layer.width - 1, layer.height - 1)
    x_pct, y_pct, h_align, v_align = _element_geometry(element)
    x, y = _box_position(x_pct, y_pct, h_align, v_align, image.size, box_size)

    # Copy the layer's raw RGBA onto a fully transparent overlay. (A masked
    # paste would multiply alpha by itself; alpha_composite below is what
    # blends the overlay with the photo.)
    overlay = Image.new('RGBA', image.size, (0, 0, 0, 0))
    overlay.paste(layer, (x, y))
    return Image.alpha_composite(image, overlay)


def render_overlay(
    image: Image.Image,
    config: Dict[str, Any],
    variables: Optional[Dict[str, str]] = None,
) -> Image.Image:
    """Render every text element of an overlay config onto an image.

    Accepts the current shape — a `texts` list where each element carries its
    own font, colors, background and a free x/y position in percent — and the
    legacy single `text` + `position` grid config, converted to one element.
    """
    if not isinstance(config, dict) or not config.get('enabled'):
        return image
    for element in _text_elements(config):
        image = _draw_text_element(image, element, variables)
    return image


def render_preview_bytes(
    image_path: Optional[str] = None,
    image_data: Optional[str] = None,
    config: Dict[str, Any] = None,
    variables: Optional[Dict[str, str]] = None,
    max_width: int = 1920,
) -> bytes:
    """Render a preview image with overlay and return as JPEG bytes.

    Args:
        image_path: Path to source image (file on disk)
        image_data: Base64-encoded image (e.g. from test-url)
        config: Overlay config dict
        variables: Template variables
        max_width: Max width for preview (downscale for performance)

    Returns:
        JPEG image bytes
    """
    if image_data:
        # Decode base64 — strip data URI prefix if present
        import base64
        b64 = image_data.split(',', 1)[-1] if ',' in image_data else image_data
        img = Image.open(BytesIO(base64.b64decode(b64)))
    else:
        img = Image.open(image_path)

    # Downscale for preview performance
    if img.width > max_width:
        ratio = max_width / img.width
        new_h = int(img.height * ratio)
        img = img.resize((max_width, new_h), Image.LANCZOS)
        # font_size is percentage-based, so it scales automatically with image size

    result = apply_overlay(img, config, variables)

    # Convert to RGB for JPEG output
    if result.mode == 'RGBA':
        bg = Image.new('RGB', result.size, (0, 0, 0))
        bg.paste(result, mask=result.split()[3])
        result = bg

    buf = BytesIO()
    result.save(buf, format='JPEG', quality=85)
    return buf.getvalue()


def process_frames_with_overlay(
    captures: list,
    config: Dict[str, Any],
    job_name: str,
    temp_dir: str,
    total_frames: int,
    progress_callback=None,
    job: Optional[dict] = None,
) -> list[str]:
    """Process capture images with the overlay (text and/or watermark).

    For each capture, resolves per-frame variables — including the capture-time
    weather stored on the row and the sunrise/sunset of that date when the
    job carries a location — and renders the overlay into temp_dir.

    Args:
        captures: List of capture tuples/rows from DB
        config: Overlay configuration dict
        job_name: Job name for {job_name} variable
        temp_dir: Directory to save processed frames
        total_frames: Total frame count for {total_frames} variable
        progress_callback: Optional callback(frame_num, total) for progress
        job: The job dict (location for sunrise/sunset variables)

    Returns:
        List of paths to processed frame images in order
    """
    from ..utils import parse_iso, get_local_timezone
    from ..helpers.file_helpers import resolve_capture_path

    output_paths = []
    # Scan every text element (legacy single `text` or the v2 `texts` array) so
    # a template that needs a lookup triggers it regardless of config shape.
    all_text = ' '.join(str(el.get('text') or '') for el in _text_elements(config))
    weather_needed = _has_any_var(all_text, WEATHER_OVERLAY_VARS)
    sunrise_needed = _has_any_var(all_text, SUN_OVERLAY_VARS)
    sunsethue_needed = _has_any_var(all_text, SUNSETHUE_OVERLAY_VARS)
    latitude = (job or {}).get('latitude')
    longitude = (job or {}).get('longitude')
    sun_needed = sunrise_needed and latitude is not None and longitude is not None
    location_known = latitude is not None and longitude is not None

    for i, capture in enumerate(captures):
        file_path = resolve_capture_path(capture[2])  # file_path column
        captured_at = capture[4]  # captured_at column

        if not os.path.isfile(file_path):
            logger.warning(f"Frame {i}: file not found: {file_path}")
            continue

        # Build per-frame variables
        variables = {
            'job_name': job_name,
            'frame': str(i + 1),
            'total_frames': str(total_frames),
        }

        dt = None
        if captured_at:
            try:
                dt = parse_iso(captured_at)
                variables.update(build_datetime_vars(dt))
            except Exception:
                variables.update(empty_datetime_vars())

        if weather_needed:
            # Always present the keys so an unresolved {temp} doesn't leak
            # into the rendered text; stored capture-time values win.
            variables.update({key: '' for key in WEATHER_OVERLAY_VARS})
            stored = _stored_weather(capture)
            if stored:
                variables.update(variables_from_stored(stored))

        if sunrise_needed:
            # Keep the tokens resolved even without a job location. Only the
            # astronomical lookup needs coordinates; the empty defaults don't.
            variables['sunrise'] = ''
            variables['sunset'] = ''
            if sun_needed:
                try:
                    if dt is not None:
                        times = sunrise_sunset(
                            dt.date(), latitude, longitude, dt.tzinfo or get_local_timezone()
                        )
                        if times:
                            variables['sunrise'] = times[0].strftime('%H:%M')
                            variables['sunset'] = times[1].strftime('%H:%M')
                except Exception as e:
                    logger.debug(f"Sunrise/sunset unavailable for frame {i}: {e}")

        if sunsethue_needed:
            # Always present the keys so an unresolved {sunset_quality} doesn't
            # leak into the rendered text; stored capture-time values win.
            variables.update({key: '' for key in SUNSETHUE_OVERLAY_VARS})
            stored = _stored_sunsethue(capture)
            if stored:
                variables.update(format_forecast(stored))
            elif dt is not None and location_known:
                # Older captures have no stored forecast — fall back to a live
                # lookup for the frame's day while it is still within the
                # provider's forecast horizon.
                try:
                    from .sunsethue import (
                        get_forecast_variables, is_within_horizon,
                    )
                    if is_within_horizon(dt.date()):
                        live, _ = get_forecast_variables(latitude, longitude, dt.date())
                        variables.update({k: v for k, v in live.items() if v})
                except Exception as e:
                    logger.debug(f"Sunsethue forecast unavailable for frame {i}: {e}")

        out_name = f"frame_{i:06d}.jpg"
        out_path = os.path.join(temp_dir, out_name)

        img = Image.open(file_path)
        result = apply_overlay(img, config, variables)
        if result.mode == 'RGBA':
            bg = Image.new('RGB', result.size, (0, 0, 0))
            bg.paste(result, mask=result.split()[3])
            result = bg
        result.save(out_path, format='JPEG', quality=95)

        output_paths.append(out_path)

        if progress_callback and (i + 1) % 50 == 0:
            progress_callback(i + 1, total_frames)

    return output_paths


def _has_any_var(text: str, names) -> bool:
    """True when the template text references any of the given variables."""
    return any('{' + name + '}' in text for name in names)


def _stored_json(capture, column: str) -> Optional[Dict[str, str]]:
    """JSON stored in a capture row column (dict rows pass through).
    Rows without the column (or with invalid JSON) yield None."""
    try:
        raw = capture[column]
    except (IndexError, KeyError, TypeError):
        return None
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _stored_weather(capture) -> Optional[Dict[str, str]]:
    """The capture-time weather JSON stored on a capture row, if any."""
    return _stored_json(capture, 'weather')


def _stored_sunsethue(capture) -> Optional[Dict[str, Any]]:
    """The capture-time Sunsethue forecast JSON stored on a capture row."""
    return _stored_json(capture, 'sunsethue')


def _has_dynamic_variables(text: str) -> bool:
    """Check if text contains per-frame dynamic variables."""
    return any('{' + v + '}' in text for v in DYNAMIC_OVERLAY_VARS)
