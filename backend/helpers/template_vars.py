"""Shared template variable definitions for naming patterns and text overlays.

Single source of truth for all template variables. Both capture naming
patterns and timelapse text overlays import from here.
"""

import re

# ---------------------------------------------------------------------------
# Master variable list:  (token_name, description, context)
#   context: 'both'    = available in naming patterns AND text overlays
#            'naming'  = capture naming patterns only
#            'overlay' = text overlays only
# ---------------------------------------------------------------------------

TEMPLATE_VARS = [
    ('job_name',     'Job name',                           'both'),
    ('count',        'Zero-padded capture count',          'naming'),
    ('timestamp',    'Compact datetime (YYYYmmdd_HHMMSS)', 'both'),
    ('date',         'Date (YYYY-MM-DD)',                  'both'),
    ('time',         'Time (HH:MM:SS)',                    'overlay'),
    ('datetime',     'Full date and time',                 'overlay'),
    ('year',         'Year (YYYY)',                         'both'),
    ('month',        'Month (01-12)',                      'both'),
    ('full_month',   'Full month name (January)',           'both'),
    ('day',          'Day of month (01-31)',               'both'),
    ('hour',         'Hour, 24-hour (00-23)',              'both'),
    ('minute',       'Minute (00-59)',                     'both'),
    ('second',       'Second (00-59)',                     'both'),
    ('frame',        'Current frame number',               'overlay'),
    ('total_frames', 'Total frame count',                  'overlay'),
    ('sunrise',      'Sunrise time (HH:MM)',               'overlay'),
    ('sunset',       'Sunset time (HH:MM)',                'overlay'),
    ('temp',         'Temperature, e.g. 12.3°C',           'overlay'),
    ('feels_like',   'Apparent temperature, e.g. 10.2°C',  'overlay'),
    ('humidity',     'Relative humidity, e.g. 78%',        'overlay'),
    ('dew_point',    'Dew point, e.g. 8.1°C',              'overlay'),
    ('wind',         'Wind speed, e.g. 15 km/h',           'overlay'),
    ('gusts',        'Wind gusts, e.g. 28 km/h',           'overlay'),
    ('wind_dir',     'Wind direction, e.g. SW',            'overlay'),
    ('pressure',     'Surface pressure, e.g. 1013 hPa',    'overlay'),
    ('pressure_msl', 'Sea-level pressure, e.g. 1015 hPa',  'overlay'),
    ('clouds',       'Cloud cover, e.g. 45%',              'overlay'),
    ('cloud_base',   'Estimated cloud base above ground, e.g. 525 m', 'overlay'),
    ('precip',       'Precipitation, e.g. 0.2 mm',         'overlay'),
    ('uv',           'UV index, e.g. 3.4',                 'overlay'),
    ('visibility',   'Visibility, e.g. 10.0 km',           'overlay'),
    ('conditions',   'Weather conditions text',            'overlay'),
    ('sunrise_quality',      'Sunsethue sunrise quality, e.g. 45%',  'overlay'),
    ('sunrise_quality_text', 'Sunsethue sunrise quality label',      'overlay'),
    ('sunrise_cloud_cover',  'Sunsethue sunrise cloud cover, e.g. 32%', 'overlay'),
    ('sunset_quality',       'Sunsethue sunset quality, e.g. 78%',   'overlay'),
    ('sunset_quality_text',  'Sunsethue sunset quality label',       'overlay'),
    ('sunset_cloud_cover',   'Sunsethue sunset cloud cover, e.g. 20%', 'overlay'),
]

# Derived per-context lists
NAMING_PATTERN_VARS = [(n, d) for n, d, c in TEMPLATE_VARS if c in ('both', 'naming')]
TEXT_OVERLAY_VARS   = [(n, d) for n, d, c in TEMPLATE_VARS if c in ('both', 'overlay')]

# Overlay variables that change per-frame (used to decide if re-render is needed)
DYNAMIC_OVERLAY_VARS = [
    'date', 'time', 'datetime', 'timestamp', 'year', 'month', 'full_month',
    'day', 'hour', 'minute', 'second', 'frame', 'total_frames',
    'sunrise', 'sunset',
    'temp', 'feels_like', 'humidity', 'dew_point', 'wind', 'gusts', 'wind_dir',
    'pressure', 'pressure_msl', 'clouds', 'cloud_base', 'precip', 'uv', 'visibility',
    'conditions',
    'sunrise_quality', 'sunrise_quality_text', 'sunrise_cloud_cover',
    'sunset_quality', 'sunset_quality_text', 'sunset_cloud_cover',
]

# Subsets used to avoid needless lookups when a template doesn't use them
WEATHER_OVERLAY_VARS = [
    'temp', 'feels_like', 'humidity', 'dew_point', 'wind', 'gusts', 'wind_dir',
    'pressure', 'pressure_msl', 'clouds', 'cloud_base', 'precip', 'uv', 'visibility',
    'conditions',
]
SUN_OVERLAY_VARS = ['sunrise', 'sunset']
SUNSETHUE_OVERLAY_VARS = [
    'sunrise_quality', 'sunrise_quality_text', 'sunrise_cloud_cover',
    'sunset_quality', 'sunset_quality_text', 'sunset_cloud_cover',
]

# ---------------------------------------------------------------------------
# Naming pattern validation
# ---------------------------------------------------------------------------

# Characters that are unsafe across Windows, macOS, Linux, NFS, SMB
_UNSAFE_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# All known variable names (any context)
_ALL_VAR_NAMES = {n for n, _, _ in TEMPLATE_VARS} | {'num'}

# Valid variable tokens for naming patterns (includes legacy 'num' alias)
_NAMING_VAR_NAMES = {n for n, _, c in TEMPLATE_VARS if c in ('both', 'naming')} | {'num'}

# Variables that exist but are overlay-only
_OVERLAY_ONLY_NAMES = {n for n, _, c in TEMPLATE_VARS if c == 'overlay'}

# Matches {var_name} tokens in a pattern
_TOKEN_RE = re.compile(r'\{([^}]+)\}')

# Allowed literal characters: alphanumeric, underscore, hyphen, dot, space
_ALLOWED_LITERAL_RE = re.compile(r'^[A-Za-z0-9 _\-\.{}]+$')


def validate_naming_pattern(pattern: str) -> str | None:
    """Validate a naming pattern for filesystem safety.

    Returns None if valid, or an error message string if invalid.
    """
    if not pattern or not pattern.strip():
        return "Naming pattern must not be empty"

    if len(pattern) > 200:
        return "Naming pattern must be 200 characters or fewer"

    # Check for filesystem-unsafe characters
    # First strip out {var} tokens, then check the remaining literal text
    literal = _TOKEN_RE.sub('', pattern)
    if _UNSAFE_FILENAME_CHARS.search(literal):
        return 'Characters not allowed: < > : " / \\ | ? *'

    if not _ALLOWED_LITERAL_RE.match(pattern):
        bad = set(re.findall(r'[^A-Za-z0-9 _\-\.{}]', literal))
        if bad:
            return f"Characters not allowed: {' '.join(sorted(bad))}"

    # Validate that all {tokens} are recognised variable names
    tokens = _TOKEN_RE.findall(pattern)
    for tok in tokens:
        name = tok.split(':')[0]  # handle legacy {num:06d} style
        if name not in _NAMING_VAR_NAMES:
            if name in _OVERLAY_ONLY_NAMES:
                return f"{{{name}}} is not allowed in naming patterns"
            valid = ', '.join(f'{{{n}}}' for n in sorted(_NAMING_VAR_NAMES))
            return f"Unknown variable {{{tok}}}. Valid variables: {valid}"

    return None


def build_datetime_vars(dt):
    """Build all datetime-derived template variables from a datetime object.

    Returns a dict usable by both naming patterns and text overlays.
    Callers can pass the full dict to str.format(); unused keys are ignored.
    """
    return {
        'timestamp':  dt.strftime('%Y%m%d_%H%M%S'),
        'date':       dt.strftime('%Y-%m-%d'),
        'time':       dt.strftime('%H:%M:%S'),
        'datetime':   dt.strftime('%Y-%m-%d %H:%M:%S'),
        'year':       dt.strftime('%Y'),
        'month':      dt.strftime('%m'),
        'full_month': dt.strftime('%B'),
        'day':        dt.strftime('%d'),
        'hour':       dt.strftime('%H'),
        'minute':     dt.strftime('%M'),
        'second':     dt.strftime('%S'),
    }


_DATETIME_KEYS = (
    'timestamp', 'date', 'time', 'datetime',
    'year', 'month', 'full_month', 'day', 'hour', 'minute', 'second',
)


def empty_datetime_vars():
    """Return empty strings for all datetime-derived variables (fallback)."""
    return {k: '' for k in _DATETIME_KEYS}
