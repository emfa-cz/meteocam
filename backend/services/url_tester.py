"""
URL testing service - validates stream URLs and captures test images
"""
import asyncio
import subprocess
import os
import base64
import tempfile
import logging

from ..models import TestUrlResponse
from .. import config
from .image_capture import _build_ffmpeg_filters
from ..helpers.url_helpers import scrub_credentials_from_text, is_youtube_url

logger = logging.getLogger(__name__)


def _get_image_dimensions(path: str) -> tuple[int, int] | tuple[None, None]:
    """Get image width and height using Pillow."""
    try:
        from PIL import Image
        with Image.open(path) as img:
            return img.size  # (width, height)
    except Exception:
        return None, None


def _probe_source_dimensions(url: str, stream_type: str = 'http') -> tuple[int, int] | tuple[None, None]:
    """Probe native source resolution using ffprobe without capturing."""
    try:
        if stream_type == 'youtube':
            from .youtube import resolve_youtube_stream_url
            url = resolve_youtube_stream_url(url)
            stream_type = 'http'
        if stream_type == 'device':
            from .capture_backends import build_probe_cmd, get_max_resolution
            probe_cmd = build_probe_cmd(url)
            if probe_cmd is None:
                # Backend doesn't use ffprobe (e.g., libcamera)
                max_w, max_h = get_max_resolution(url)
                return (max_w, max_h) if max_w else (None, None)
            cmd = probe_cmd
        else:
            cmd = ['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                   '-show_entries', 'stream=width,height', '-of', 'csv=p=0']
            if stream_type == 'rtsp':
                cmd.extend(['-rtsp_transport', 'tcp'])
            cmd.append(url)
        
        result = subprocess.run(cmd, capture_output=True, timeout=config.FFMPEG_TIMEOUT, check=False)
        if result.returncode == 0:
            parts = result.stdout.decode().strip().split(',')
            if len(parts) >= 2:
                return int(parts[0]), int(parts[1])
    except Exception:
        pass
    return None, None


# Magic-byte prefixes of common still-image formats, used as a last-resort
# signal when a server sends no useful Content-Type. WEBP ("RIFF....WEBP")
# is checked separately because a bare RIFF header is shared with other media.
_IMAGE_MAGIC = (
    b'\xff\xd8\xff',        # JPEG
    b'\x89PNG\r\n\x1a\n',   # PNG
    b'GIF87a', b'GIF89a',   # GIF
    b'BM',                  # BMP
)
_STREAM_APPLICATION_TYPES = (
    'application/vnd.apple.mpegurl',
    'application/x-mpegurl',
    'application/dash+xml',
)


def _looks_like_image(data: bytes) -> bool:
    """Heuristic: does this byte prefix look like a still image?"""
    if not data:
        return False
    if any(data.startswith(magic) for magic in _IMAGE_MAGIC):
        return True
    if data.startswith(b'RIFF') and len(data) >= 12 and data[8:12] == b'WEBP':
        return True
    return False


def _build_http_request(url: str, method: str = 'GET', extra_headers: dict | None = None):
    """Build a urllib Request for `url`, turning any `user:pass@host` userinfo
    into an explicit Basic-Auth header so it survives on every Python version."""
    import urllib.request
    from urllib.parse import urlsplit, urlunsplit, unquote

    headers = {'User-Agent': 'Meteocam'}
    if extra_headers:
        headers.update(extra_headers)
    request_url = url
    try:
        parts = urlsplit(url)
        if parts.username is not None:
            pwd = unquote(parts.password) if parts.password else ''
            token = base64.b64encode(f"{unquote(parts.username)}:{pwd}".encode()).decode()
            headers['Authorization'] = f'Basic {token}'
            netloc = parts.hostname or ''
            if parts.port:
                netloc = f"{netloc}:{parts.port}"
            request_url = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    except Exception:
        request_url = url
    return urllib.request.Request(request_url, headers=headers, method=method)


def _probe_response_headers(url: str, timeout: int, method: str = 'HEAD'):
    """Return response headers from a lightweight probe, or None if it failed.

    A server that rejects HEAD (405/501) yields None so the caller falls back
    to a bounded GET probe."""
    import urllib.request
    import urllib.error
    try:
        req = _build_http_request(url, method=method)
        resp = urllib.request.urlopen(req, timeout=timeout)
        try:
            return resp.headers
        finally:
            resp.close()
    except urllib.error.HTTPError as e:
        if e.code in (403, 405, 501):
            return None
        return getattr(e, 'headers', None)
    except Exception:
        return None


def _classify_http_source(headers) -> str | None:
    """Map a response's Content-Type to 'image', 'stream' or None (unknown)."""
    if headers is None:
        return None
    ctype = (headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
    if not ctype:
        return None
    if 'multipart/x-mixed-replace' in ctype:
        return 'stream'   # MJPEG
    if ctype.startswith('video/'):
        return 'stream'
    if ctype in _STREAM_APPLICATION_TYPES:
        return 'stream'
    if ctype.startswith('image/'):
        return 'image'
    return None


def _probe_get_prefix(url: str, timeout: int, max_bytes: int = 1_000_000):
    """GET a bounded prefix of the body. Returns (bytes, headers, truncated)."""
    import urllib.request
    try:
        req = _build_http_request(url, method='GET')
        resp = urllib.request.urlopen(req, timeout=timeout)
        try:
            headers = resp.headers
            chunk = resp.read(max_bytes + 1)
        finally:
            resp.close()
        return chunk, headers, len(chunk) > max_bytes
    except Exception:
        return b'', None, False


def detect_http_source_mode(url: str, timeout: int | None = None) -> str | None:
    """Decide whether an HTTP URL is a periodically-updated still image or a
    live stream (MJPEG/HTTP video), without downloading a whole stream.

    Returns 'image', 'stream', or None when undecidable. Never raises — an
    unknown source simply falls back to the existing stream behaviour.
    """
    if not url:
        return None
    timeout = timeout or config.FFMPEG_TIMEOUT
    lower = url.lower()
    if lower.startswith(('rtsp://', 'rtsps://')) or url.startswith('/dev/'):
        return 'stream'
    if not lower.startswith(('http://', 'https://')):
        return None

    # 1) Cheap HEAD probe — settles well-behaved servers in one request.
    mode = _classify_http_source(_probe_response_headers(url, timeout, method='HEAD'))
    if mode:
        return mode

    # 2) Bounded GET probe. A still image reaches EOF quickly; a live stream
    #    keeps producing data past the cap, or advertises an image type with
    #    no finite length and no decodable image prefix.
    body, headers, truncated = _probe_get_prefix(url, timeout)
    if truncated:
        return 'stream'
    mode = _classify_http_source(headers)
    if mode:
        return mode
    if body and _looks_like_image(body):
        return 'image'
    return None


async def test_stream_url(url: str, stream_type: str = None,
                          quality: str = 'maximum', resolution: str = 'native') -> TestUrlResponse:
    """
    Test a stream URL by attempting to capture a single frame.

    Runs the actual (blocking) ffmpeg/ffprobe subprocess calls in a worker
    thread via asyncio.to_thread — this is invoked interactively from the UI
    and can take up to FFMPEG_TIMEOUT seconds, so it must never stall the
    asyncio event loop for other concurrent requests.

    Args:
        url: The stream URL to test
        stream_type: Either 'http', 'rtsp', 'youtube' or 'device' (auto-detected if not provided)
        quality: Capture quality preset (maximum/high/medium/low)
        resolution: 'native' or 'WxH' string
        
    Returns:
        TestUrlResponse with success status, test image info, and source dimensions
    """
    return await asyncio.to_thread(_test_stream_url_sync, url, stream_type, quality, resolution)


def _test_stream_url_sync(url: str, stream_type: str = None,
                          quality: str = 'maximum', resolution: str = 'native') -> TestUrlResponse:
    """Blocking implementation of test_stream_url(); always call via the
    async wrapper above so this runs off the event loop thread."""
    try:
        # Auto-detect stream type if not provided
        if stream_type is None:
            if url.startswith('/dev/video'):
                stream_type = 'device'
            elif url.lower().startswith('rtsp://') or url.lower().startswith('rtsps://'):
                stream_type = 'rtsp'
            elif is_youtube_url(url):
                stream_type = 'youtube'
            else:
                stream_type = 'http'
        
        # Check device availability for device streams
        if stream_type == 'device':
            import os as _os
            if not _os.path.exists(url):
                return TestUrlResponse(
                    success=False,
                    message=f"Error: Device {url} not found. Ensure it is mapped in your Docker configuration."
                )

        # A YouTube page must be resolved to a playable media URL first.
        probe_url = url
        if stream_type == 'youtube':
            from .youtube import resolve_youtube_stream_url, YouTubeResolveError
            try:
                probe_url = resolve_youtube_stream_url(url)
            except YouTubeResolveError as e:
                return TestUrlResponse(success=False, message=f"YouTube Error: {e}")
        
        # Create temp file for test capture
        with tempfile.NamedTemporaryFile(suffix='.jpg', delete=False) as tmp:
            output_path = tmp.name
        
        # Build ffmpeg command with quality/resolution settings
        if stream_type == 'device':
            from .capture_backends import build_capture_cmd
            cmd = build_capture_cmd(url, output_path, list(_build_ffmpeg_filters(quality, resolution)))
            if cmd is None:
                return TestUrlResponse(
                    success=False,
                    message=f"Error: No capture backend available for {url}"
                )
        elif stream_type == 'rtsp':
            cmd = [
                'ffmpeg',
                '-loglevel', 'error',
                '-rtsp_transport', 'tcp',
                '-i', url,
                '-frames:v', '1',
                *_build_ffmpeg_filters(quality, resolution),
                '-y',
                output_path
            ]
        else:  # http / resolved youtube
            cmd = [
                'ffmpeg',
                '-loglevel', 'error',
                '-i', probe_url,
                '-frames:v', '1',
                *_build_ffmpeg_filters(quality, resolution),
                '-y',
                output_path
            ]
        
        result = subprocess.run(
            cmd,
            capture_output=True,
            timeout=config.FFMPEG_TIMEOUT,
            check=False
        )
        
        if result.returncode == 0 and os.path.exists(output_path):
            file_size = os.path.getsize(output_path)
            
            # Detect native source dimensions (before any scaling)
            source_width, source_height = _probe_source_dimensions(
                probe_url, 'http' if stream_type == 'youtube' else stream_type)
            # Fallback: if probe fails and no scaling was applied, use image dimensions
            if source_width is None and (not resolution or resolution == 'native'):
                source_width, source_height = _get_image_dimensions(output_path)
            
            # Read and encode image as base64
            with open(output_path, 'rb') as img_file:
                image_bytes = img_file.read()
                image_base64 = base64.b64encode(image_bytes).decode('utf-8')
            
            # Clean up temp file immediately
            os.remove(output_path)
            
            return TestUrlResponse(
                success=True,
                message="Successfully captured test image",
                image_data=f"data:image/jpeg;base64,{image_base64}",
                image_size=file_size,
                source_width=source_width,
                source_height=source_height,
                source_mode=(detect_http_source_mode(url) if stream_type == 'http' else None),
            )
        else:
            # Clean up temp file
            if os.path.exists(output_path):
                os.remove(output_path)
            
            error_msg = result.stderr.decode() if result.stderr else "Unknown error"
            return TestUrlResponse(
                success=False,
                message=f"Error: Please check the URL. {error_msg[:100]}"
            )
            
    except subprocess.TimeoutExpired:
        return TestUrlResponse(
            success=False,
            message="Error: Connection timed out. Please check the URL."
        )
    except Exception as e:
        logger.error(f"Error testing URL: {scrub_credentials_from_text(str(e), url)}")
        return TestUrlResponse(
            success=False,
            message=f"Error: {str(e)}"
        )
