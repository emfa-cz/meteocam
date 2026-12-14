"""
ffmpeg encoder discovery and per-encoder argument mapping.

Hardware encoders are only offered when ffmpeg both knows about them *and*
can actually run a tiny test encode — a build with NVENC/QSV compiled in but
no usable device is common, and VAAPI additionally needs a render node passed
into the container. Results are cached per process.

'auto' resolves to the first working hardware encoder in a fixed preference
order, falling back to libx264.
"""
import glob
import logging
import os
import subprocess
import threading
import time
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)

ENCODERS = [
    ("libx264", "Software (x264)"),
    ("h264_nvenc", "NVIDIA NVENC"),
    ("h264_qsv", "Intel Quick Sync"),
    ("h264_vaapi", "VAAPI (Linux render node)"),
    ("h264_v4l2m2m", "V4L2 (Raspberry Pi)"),
]

AUTO_PREFERENCE = ["h264_nvenc", "h264_qsv", "h264_vaapi", "h264_v4l2m2m", "libx264"]

SOFTWARE_ENCODER = "libx264"

# quality preset -> encoder-specific rate control value
#
# libx264 'maximum' deliberately stops at CRF 12 instead of 0. CRF 0 is
# lossless, and x264 tags *any* lossless stream (even 4:2:0) as H.264
# "High 4:4:4 Predictive". Firefox (and Safari, plus most hardware decoders
# on phones/TVs) only implements Constrained Baseline/Main/High, so such a
# file fails with "No video with supported format and MIME type found" even
# though Chrome plays it. CRF 12 is visually lossless and stays High profile.
_QUALITY_VALUES = {
    "libx264":      {"low": "28", "medium": "23", "high": "18", "maximum": "12"},
    "h264_nvenc":   {"low": "35", "medium": "30", "high": "25", "maximum": "19"},
    "h264_qsv":     {"low": "34", "medium": "28", "high": "22", "maximum": "15"},
    "h264_vaapi":   {"low": "34", "medium": "28", "high": "23", "maximum": "18"},
    "h264_v4l2m2m": {"low": "1M", "medium": "2M", "high": "6M", "maximum": "12M"},
}

_PROBE_TTL = 3600  # re-probe once an hour at most
_probe_cache: dict = {}
_probe_lock = threading.Lock()


def known_encoders() -> List[str]:
    return [name for name, _ in ENCODERS]


def label_for(encoder: str) -> str:
    for name, label in ENCODERS:
        if name == encoder:
            return label
    return encoder


def vaapi_device() -> Optional[str]:
    """First DRM render node, e.g. /dev/dri/renderD128 (None when absent)."""
    for path in sorted(glob.glob("/dev/dri/renderD*")):
        if os.path.exists(path):
            return path
    return None


def _probe_command(encoder: str) -> Optional[list]:
    cmd = [
        "ffmpeg", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=black:s=128x96:d=0.2",
        "-frames:v", "2",
    ]
    if encoder == "h264_vaapi":
        device = vaapi_device()
        if not device:
            return None
        cmd += ["-vaapi_device", device, "-vf", "format=nv12,hwupload"]
    elif encoder == "h264_v4l2m2m":
        if not glob.glob("/dev/video*"):
            return None
    cmd += codec_args(encoder, "low")
    cmd += ["-f", "null", "-"]
    return cmd


def _probe(encoder: str) -> Tuple[bool, str]:
    """Run a tiny real encode; (available, reason when not)."""
    if encoder not in known_encoders():
        return False, "unknown encoder"

    cmd = _probe_command(encoder)
    if cmd is None:
        if encoder == "h264_vaapi":
            return False, "no /dev/dri render node"
        if encoder == "h264_v4l2m2m":
            return False, "no /dev/video* device"
        return False, "not usable"

    try:
        result = subprocess.run(cmd, capture_output=True, timeout=15)
        if result.returncode == 0:
            return True, "ok"
        detail = (result.stderr.decode("utf-8", "ignore").strip().splitlines() or [""])[-1]
        return False, detail[:160] or "encode test failed"
    except FileNotFoundError:
        return False, "ffmpeg not found"
    except subprocess.TimeoutExpired:
        return False, "encode test timed out"
    except Exception as e:
        return False, str(e)[:160]


def is_supported(encoder: str) -> Tuple[bool, str]:
    """Cached probe result for one encoder. Software x264 is always offered —
    it is the guaranteed fallback, and if ffmpeg itself is missing every
    build fails with a clear error regardless."""
    if encoder == SOFTWARE_ENCODER:
        return True, "ok"

    now = time.time()
    with _probe_lock:
        cached = _probe_cache.get(encoder)
        if cached and now - cached[0] < _PROBE_TTL:
            return cached[1], cached[2]

    result = _probe(encoder)
    with _probe_lock:
        _probe_cache[encoder] = (now, result[0], result[1])
    if result[0]:
        logger.info(f"Encoder available: {encoder} ({label_for(encoder)})")
    else:
        logger.debug(f"Encoder unavailable: {encoder} - {result[1]}")
    return result


def available_encoders(force: bool = False) -> List[dict]:
    """All known encoders with availability, for the settings UI."""
    if force:
        with _probe_lock:
            _probe_cache.clear()
    out = []
    for name, label in ENCODERS:
        ok, reason = is_supported(name)
        out.append({
            "id": name,
            "label": label,
            "available": ok,
            "reason": "" if ok else reason,
        })
    return out


def resolve(encoder: Optional[str]) -> str:
    """Turn a stored encoder choice (possibly 'auto') into a concrete one."""
    if encoder and encoder != "auto" and encoder in known_encoders():
        ok, _ = is_supported(encoder)
        if ok:
            return encoder
        logger.warning(f"Requested encoder {encoder} is not usable, falling back")
    for candidate in AUTO_PREFERENCE:
        ok, _ = is_supported(candidate)
        if ok:
            return candidate
    return SOFTWARE_ENCODER


def extra_input_args(encoder: str) -> List[str]:
    """Flags that must precede `-i` (the VAAPI device)."""
    if encoder == "h264_vaapi":
        device = vaapi_device()
        if device:
            return ["-vaapi_device", device]
    return []


def append_video_filters(encoder: str, base_filter: Optional[str]) -> Optional[str]:
    """Append any filter-chain steps an encoder needs (VAAPI upload)."""
    if encoder == "h264_vaapi":
        return f"{base_filter},format=nv12,hwupload" if base_filter else "format=nv12,hwupload"
    return base_filter


def codec_args(encoder: str, quality: str) -> List[str]:
    """ffmpeg output flags (`-c:v` plus rate control) for an encoder+quality."""
    if encoder not in _QUALITY_VALUES:
        encoder = SOFTWARE_ENCODER
    value = _QUALITY_VALUES[encoder].get(quality, _QUALITY_VALUES[encoder]["medium"])

    if encoder == "libx264":
        # Pin the profile so a future rate-control change can never silently
        # produce a profile Firefox/Safari cannot decode again.
        return ["-c:v", "libx264", "-profile:v", "high", "-crf", value, "-preset", "medium"]
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", value, "-b:v", "0"]
    if encoder == "h264_qsv":
        return ["-c:v", "h264_qsv", "-global_quality", value]
    if encoder == "h264_vaapi":
        return ["-c:v", "h264_vaapi", "-qp", value]
    if encoder == "h264_v4l2m2m":
        return ["-c:v", "h264_v4l2m2m", "-b:v", value]
    return ["-c:v", "libx264", "-profile:v", "high", "-crf", value, "-preset", "medium"]


def needs_pixel_format(encoder: str) -> bool:
    """Whether `-pix_fmt yuv420p` should be added (software encoders need it
    explicitly for broad player compatibility; hardware ones handle it)."""
    return encoder in ("libx264", "h264_v4l2m2m")
