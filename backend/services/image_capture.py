"""
Image capture service - handles capturing images from HTTP and RTSP streams
"""
import subprocess
import os
import re
import base64
import hashlib
import tempfile
import urllib.request
import urllib.error
from typing import Dict, Any, Optional
import logging

from ..database import get_db
from .. import config
from ..utils import get_now, to_iso, get_local_timezone
from .thumbnail_generator import generate_thumbnail
from .sun import sunrise_sunset
from .weather import get_current_variables
from ..helpers.file_helpers import resolve_capture_path, make_relative, overlay_companion_path
from ..helpers.template_vars import (
    build_datetime_vars, WEATHER_OVERLAY_VARS, SUNSETHUE_OVERLAY_VARS,
)
from ..helpers.url_helpers import redact_url_credentials, scrub_credentials_from_text

logger = logging.getLogger(__name__)

# Maps quality presets to ffmpeg -q:v values (lower = better quality, 2-31 range)
QUALITY_MAP = {
    'maximum': '2',
    'high': '5',
    'medium': '10',
    'low': '20',
}


def _build_ffmpeg_filters(quality: str = 'maximum', resolution: str = 'native') -> list[str]:
    """Build ffmpeg quality and resolution flags for capture commands."""
    import re
    flags = []
    q_val = QUALITY_MAP.get(quality, '2')
    flags.extend(['-q:v', q_val])
    if resolution and resolution != 'native':
        if not re.match(r'^\d+x\d+$', resolution):
            raise ValueError(f"Invalid resolution format: {resolution}")
        flags.extend(['-vf', f'scale={resolution.replace("x", ":")}'])
    return flags


def capture_image(job: Dict[str, Any], force: bool = False) -> tuple[bool, Optional[str], bool]:
    """
    Capture an image from a video stream or a periodically-updated static image.

    Args:
        job: Job dictionary with capture configuration
        force: When True, always store a snapshot even when a static-image
               source has not changed (used by manual capture).

    Returns:
        tuple: (success, error_message, captured) where ``captured`` is False
               only when a static-image source returned the same image as the
               last stored snapshot — in that case no file or DB row is written.
    """
    try:
        # Get current capture count
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT capture_count FROM jobs WHERE id = ?", (job['id'],))
            row = cursor.fetchone()
            if row is None:
                return (False, f"Job {job['id']} no longer exists", False)
            capture_count = row[0]
        
        # Generate filename and hierarchical path structure
        now = get_now()
        pattern = job['naming_pattern']
        count_val = capture_count + 1
        
        # Replace {count} with zero-padded number before .format()
        pattern = pattern.replace('{count}', f'{count_val:06d}')
        
        # Replace remaining placeholders (backward compat: {num:06d}, {timestamp}, etc.)
        dt_vars = build_datetime_vars(now)
        filename = pattern.format(
            job_name=job['name'],
            num=count_val,
            **dt_vars,
        )

        # Defense-in-depth: sanitize resolved filename in case job_name contains unsafe chars
        filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', filename)
        filename += ".jpg"
        
        # Create hierarchical directory structure: job/year/month/day/hour/
        abs_capture_path = resolve_capture_path(job['capture_path'])
        date_path = os.path.join(
            abs_capture_path,
            str(now.year),
            f"{now.month:02d}",
            f"{now.day:02d}",
            f"{now.hour:02d}"
        )
        output_path = os.path.join(date_path, filename)
        
        # Capture based on stream type. The output directory is created lazily
        # right before a frame is written: an unchanged static image must not
        # leave empty per-hour directories behind.
        quality = job.get('capture_quality', 'maximum') or 'maximum'
        resolution = job.get('capture_resolution', 'native') or 'native'
        changed = True  # False only for an unchanged static image
        if job['stream_type'] == 'device':
            os.makedirs(date_path, exist_ok=True)
            success, error_msg = _capture_device(job['url'], output_path, quality, resolution)
        elif job['stream_type'] == 'rtsp':
            os.makedirs(date_path, exist_ok=True)
            success, error_msg = _capture_rtsp(job['url'], output_path, quality, resolution)
        elif job['stream_type'] == 'youtube':
            os.makedirs(date_path, exist_ok=True)
            success, error_msg = _capture_youtube(job['url'], output_path, quality, resolution)
        elif _resolve_http_source_mode(job) == 'image':
            success, error_msg, changed = _capture_static_image(
                job, output_path, quality, resolution, force)
        else:  # http live stream
            os.makedirs(date_path, exist_ok=True)
            success, error_msg = _capture_http(job['url'], output_path, quality, resolution)

        if success and not changed:
            # The remote image is identical to the last snapshot: record that
            # the check succeeded without creating a duplicate capture.
            logger.debug(f"Static image unchanged for job {job['id']}; no snapshot stored")
            return True, None, False

        if success and os.path.exists(output_path):
            # Optionally burn the text overlay into the capture itself before
            # the size/thumbnail/DB work, so 'snapshots' mode stores (and
            # thumbnails) the overlaid frame.
            weather_vars, weather_json = _fetch_weather_for_job(job)
            sunsethue_vars, sunsethue_json = _fetch_sunsethue_for_job(job, now)
            _maybe_bake_overlay(job, output_path, now, count_val, weather_vars, sunsethue_vars)

            file_size = os.path.getsize(output_path)
            
            # Detect and persist native source dimensions on first capture
            if not job.get('source_width'):
                try:
                    from .url_tester import _probe_source_dimensions
                    stream_type = job.get('stream_type', 'http')
                    sw, sh = _probe_source_dimensions(job['url'], stream_type)
                    if sw and sh:
                        with get_db() as conn:
                            conn.cursor().execute(
                                "UPDATE jobs SET source_width = ?, source_height = ? WHERE id = ?",
                                (sw, sh, job['id'])
                            )
                except Exception as e:
                    logger.debug(f"Could not detect source dimensions for job {job['id']}: {e}")
            
            # Generate thumbnail for the captured image. generate_thumbnail()
            # reports failures through its return value (it never raises), so
            # ignoring the tuple used to hide broken thumbnails entirely.
            thumb_ok, thumb_err = generate_thumbnail(output_path)
            if not thumb_ok:
                logger.warning(
                    f"Thumbnail generation failed for {output_path}: {thumb_err}"
                )
            
            # Record capture in database
            with get_db() as conn:
                cursor = conn.cursor()
                
                # Insert capture record (store path relative to captures base)
                from .import_service import get_captures_path
                rel_output = make_relative(output_path, get_captures_path())
                cursor.execute("""
                    INSERT INTO captures (job_id, file_path, file_size, captured_at, weather, sunsethue)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (job['id'], rel_output, file_size, to_iso(get_now()), weather_json, sunsethue_json))
                
                # Update job statistics and clear warning message
                cursor.execute("""
                    UPDATE jobs
                    SET capture_count = capture_count + 1,
                        storage_size = storage_size + ?,
                        updated_at = ?,
                        warning_message = NULL
                    WHERE id = ?
                """, (file_size, to_iso(get_now()), job['id']))
            
            logger.info(f"Captured image for job '{job['name']}' (ID: {job['id']}): {filename}")
            return True, None, True
        
        return False, error_msg or "Unknown capture error", False
        
    except Exception as e:
        logger.error(f"Error capturing image for job {job['id']}: {e}")
        return False, f"Exception: {str(e)}", False


def _fetch_weather_for_job(job: Dict[str, Any]) -> tuple:
    """(overlay variables, raw JSON) for the job's location, or ({}, None)."""
    latitude = job.get('latitude')
    longitude = job.get('longitude')
    if latitude is None or longitude is None:
        return {}, None
    try:
        return get_current_variables(latitude, longitude)
    except Exception as e:
        logger.warning(f"Weather lookup failed for job {job.get('id')}: {e}")
        return {}, None


def _fetch_sunsethue_for_job(job: Dict[str, Any], now) -> tuple:
    """(overlay variables, raw JSON) for the job's Sunsethue forecast, or ({}, None).

    Only runs when a job location is set, an API key is configured, and the
    job's overlay actually references a Sunsethue variable — so a job that
    never shows one doesn't spend API credits."""
    from .sunsethue import get_forecast_variables, get_api_key
    from .text_overlay import job_uses_sunsethue

    latitude = job.get('latitude')
    longitude = job.get('longitude')
    if latitude is None or longitude is None:
        return {}, None
    try:
        if not get_api_key():
            return {}, None
        if not job_uses_sunsethue(job):
            return {}, None
        return get_forecast_variables(latitude, longitude, now.date())
    except Exception as e:
        logger.warning(f"Sunsethue lookup failed for job {job.get('id')}: {e}")
        return {}, None


def _maybe_bake_overlay(job: Dict[str, Any], output_path: str, now, frame_number: int,
                        weather_vars: Optional[Dict[str, str]] = None,
                        sunsethue_vars: Optional[Dict[str, str]] = None) -> None:
    """Burn the job's text overlay (and/or watermark) into the snapshot, when
    configured to.

    Overlay target "snapshots" overwrites the capture in place; "both" keeps
    the clean capture and writes an overlaid twin created by
    `overlay_companion_path`. "timelapse" (the default) does nothing here —
    the overlay is applied during the video build instead.

    Baking failures must never fail the capture, so everything is guarded.
    """
    try:
        from .text_overlay import job_overlay_config, overlay_target, bake_overlay_to_file
        config = job_overlay_config(job)
        if not config:
            return
        target = overlay_target(config)
        if target not in ('snapshots', 'both'):
            return

        output = overlay_companion_path(output_path) if target == 'both' else None
        # `{total_frames}` is only known once a build runs; for a baked
        # snapshot it shows the count at capture time (frames so far).
        variables = {
            'job_name': job['name'],
            'frame': str(frame_number),
            'total_frames': str(frame_number),
        }
        variables.update(build_datetime_vars(now))
        if weather_vars:
            variables.update(weather_vars)
        if sunsethue_vars:
            variables.update(sunsethue_vars)
        # Defaults so a template never leaks a literal {temp}/{sunrise}/... when
        # the location is unset or a lookup failed.
        for key in (*WEATHER_OVERLAY_VARS, 'sunrise', 'sunset', *SUNSETHUE_OVERLAY_VARS):
            variables.setdefault(key, '')
        if job.get('latitude') is not None and job.get('longitude') is not None:
            try:
                times = sunrise_sunset(
                    now.date(), job['latitude'], job['longitude'],
                    now.tzinfo or get_local_timezone(),
                )
                if times:
                    variables['sunrise'] = times[0].strftime('%H:%M')
                    variables['sunset'] = times[1].strftime('%H:%M')
            except Exception as e:
                logger.debug(f"Sunrise/sunset unavailable for job {job.get('id')}: {e}")

        bake_overlay_to_file(output_path, config, variables, output_path=output)
        logger.info(f"Baked overlay into capture ({target}): {output or output_path}")
    except Exception as e:
        logger.warning(f"Failed to bake overlay into {output_path}: {e}")


def _resolve_http_source_mode(job: Dict[str, Any]) -> str:
    """Resolve an HTTP job's effective source kind: 'image' or 'stream'.

    Honors an explicit user choice; for 'auto' it runs a one-time detection and
    persists the result so later captures skip the probe. An undecidable source
    falls back to 'stream' (the original behaviour) and is re-probed later.
    """
    mode = (job.get('source_mode') or 'auto').lower()
    if mode in ('image', 'stream'):
        return mode

    detected = job.get('detected_source_mode')
    if not detected:
        try:
            from .url_tester import detect_http_source_mode
            detected = detect_http_source_mode(job['url'])
        except Exception as e:
            logger.debug(f"Source detection failed for job {job.get('id')}: {e}")
            detected = None
        if detected:
            _persist_detected_source_mode(job['id'], detected)
        else:
            return 'stream'
    return detected


def _persist_detected_source_mode(job_id: int, mode: str) -> None:
    """Persist the one-time auto-detection result for an HTTP job."""
    try:
        with get_db() as conn:
            conn.cursor().execute(
                "UPDATE jobs SET detected_source_mode = ?, updated_at = ? WHERE id = ?",
                (mode, to_iso(get_now()), job_id),
            )
    except Exception as e:
        logger.debug(f"Could not persist detected source mode for job {job_id}: {e}")


def _store_image_state(job_id: int, etag: Optional[str], last_modified: Optional[str],
                       digest: str) -> None:
    """Remember the HTTP validators + content hash of the last stored snapshot."""
    try:
        with get_db() as conn:
            conn.cursor().execute(
                "UPDATE jobs SET image_etag = ?, image_last_modified = ?, image_hash = ? WHERE id = ?",
                (etag, last_modified, digest, job_id),
            )
    except Exception as e:
        logger.debug(f"Could not store image state for job {job_id}: {e}")


def _fetch_remote_image(url: str, etag: Optional[str], last_modified: Optional[str]):
    """GET a remote image, honoring conditional headers.

    Returns ``(not_modified, body, etag, last_modified, content_type)``. Raises
    on network errors; the caller redacts and formats the message.
    """
    headers = {'User-Agent': 'Meteocam'}
    request_url = url
    try:
        from urllib.parse import urlsplit, urlunsplit, unquote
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

    if etag:
        headers['If-None-Match'] = etag
    if last_modified:
        headers['If-Modified-Since'] = last_modified

    req = urllib.request.Request(request_url, headers=headers, method='GET')
    try:
        resp = urllib.request.urlopen(req, timeout=config.FFMPEG_TIMEOUT)
    except urllib.error.HTTPError as e:
        if e.code == 304:
            # Server confirms the image is unchanged.
            return True, None, etag, last_modified, None
        raise
    with resp:
        body = resp.read()
        return (False, body, resp.headers.get('ETag'),
                resp.headers.get('Last-Modified'), resp.headers.get('Content-Type'))


def _capture_static_image(job: Dict[str, Any], output_path: str, quality: str,
                          resolution: str, force: bool) -> tuple[bool, Optional[str], bool]:
    """Fetch a static image and store it only when it changed.

    Returns ``(success, error_message, changed)``. ``changed`` is False when the
    remote bytes match the last stored snapshot, so callers can skip all
    downstream work (thumbnail, DB row, counters).
    """
    url = job['url']
    # Conditional headers are skipped for a forced capture so the server always
    # returns the (possibly identical) body.
    etag = None if force else job.get('image_etag')
    last_modified = None if force else job.get('image_last_modified')

    try:
        not_modified, body, new_etag, new_lm, _ctype = _fetch_remote_image(url, etag, last_modified)
    except Exception as e:
        msg = scrub_credentials_from_text(str(e), url)
        logger.error(f"Static image fetch failed for job {job.get('id')}: {msg}")
        return False, f"HTTP Error: {msg[:120]}", False

    if not_modified:
        return True, None, False

    digest = hashlib.sha256(body or b'').hexdigest()
    if not force and job.get('image_hash') and digest == job['image_hash']:
        # Identical bytes even though the server skipped the conditional reply:
        # refresh the validators, but don't store a duplicate.
        _store_image_state(job['id'], new_etag, new_lm, digest)
        return True, None, False

    is_jpeg = (body or b'').startswith(b'\xff\xd8\xff')
    tmp_path = None
    try:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        if is_jpeg and quality == 'maximum' and (not resolution or resolution == 'native'):
            # No transform requested and the source is already JPEG: keep the
            # downloaded bytes verbatim to avoid needless generation loss.
            with open(output_path, 'wb') as f:
                f.write(body or b'')
        else:
            with tempfile.NamedTemporaryFile(suffix='.src', delete=False) as tmp:
                tmp.write(body or b'')
                tmp_path = tmp.name
            cmd = [
                'ffmpeg', '-loglevel', 'error',
                '-i', tmp_path,
                '-frames:v', '1',
                *_build_ffmpeg_filters(quality, resolution),
                '-y', output_path,
            ]
            result = subprocess.run(cmd, capture_output=True,
                                    timeout=config.FFMPEG_TIMEOUT, check=False)
            if result.returncode != 0:
                logger.error(f"Static image post-processing failed for job {job.get('id')}")
                return False, "HTTP Error: could not process the downloaded image", False
    except Exception as e:
        logger.error(f"Static image store failed for job {job.get('id')}: {str(e)}")
        return False, f"HTTP Error: {str(e)[:120]}", False
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    _store_image_state(job['id'], new_etag, new_lm, digest)
    return True, None, True


def _capture_rtsp(url: str, output_path: str, quality: str = 'maximum', resolution: str = 'native') -> tuple[bool, Optional[str]]:
    """Capture from RTSP stream using FFMPEG over TCP"""
    try:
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
        
        result = subprocess.run(
            cmd,
            capture_output=True,
            timeout=config.FFMPEG_TIMEOUT,
            check=False
        )
        
        if result.returncode == 0:
            return True, None
        else:
            error_msg = result.stderr.decode('utf-8').strip() if result.stderr else "RTSP capture failed"
            # RTSP URLs commonly embed credentials (rtsp://user:pass@host/...)
            # and ffmpeg's stderr sometimes echoes the input URL verbatim on
            # connection failure -- redact before logging either.
            logger.error(f"RTSP capture failed: {scrub_credentials_from_text(error_msg, url)}")
            return False, f"RTSP Error: Stream unreachable or invalid"
        
    except subprocess.TimeoutExpired:
        logger.error(f"RTSP capture timed out: {redact_url_credentials(url)}")
        return False, "RTSP Error: Connection timeout"
    except Exception as e:
        logger.error(f"RTSP capture error: {scrub_credentials_from_text(str(e), url)}")
        return False, f"RTSP Error: {str(e)}"


def _capture_youtube(url: str, output_path: str, quality: str = 'maximum',
                     resolution: str = 'native') -> tuple[bool, Optional[str]]:
    """Capture a frame from a YouTube live stream.

    yt-dlp resolves the watch/live page to a temporary direct media URL;
    ffmpeg then captures it through the normal HTTP path.
    """
    try:
        from .youtube import resolve_youtube_stream_url, YouTubeResolveError
        stream_url = resolve_youtube_stream_url(url)
    except YouTubeResolveError as e:
        return False, f"YouTube Error: {e}"
    except Exception as e:
        logger.error(f"YouTube capture error: {scrub_credentials_from_text(str(e), url)}")
        return False, f"YouTube Error: {str(e)[:120]}"

    success, error_msg = _capture_http(stream_url, output_path, quality, resolution)
    if success:
        return True, None
    # _capture_http phrases failures as HTTP errors; this source is YouTube.
    message = error_msg or "YouTube Error: could not capture a frame"
    return False, message.replace("HTTP Error:", "YouTube Error:")


def _capture_http(url: str, output_path: str, quality: str = 'maximum', resolution: str = 'native') -> tuple[bool, Optional[str]]:
    """Capture from HTTP stream using FFMPEG"""
    try:
        cmd = [
            'ffmpeg',
            '-loglevel', 'error',
            '-i', url,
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
        
        if result.returncode == 0:
            return True, None
        else:
            error_msg = result.stderr.decode('utf-8').strip() if result.stderr else "HTTP capture failed"
            # HTTP(S) URLs can also embed basic-auth credentials
            # (http://user:pass@host/...) -- redact before logging.
            logger.error(f"HTTP capture failed: {scrub_credentials_from_text(error_msg, url)}")
            return False, "HTTP Error: Stream unreachable or invalid"
        
    except subprocess.TimeoutExpired:
        logger.error(f"HTTP capture timed out: {redact_url_credentials(url)}")
        return False, "HTTP Error: Connection timeout"
    except Exception as e:
        logger.error(f"HTTP capture error: {scrub_credentials_from_text(str(e), url)}")
        return False, f"HTTP Error: {str(e)}"


def _capture_device(device_path: str, output_path: str, quality: str = 'maximum', resolution: str = 'native') -> tuple[bool, Optional[str]]:
    """Capture from a local video device using the appropriate backend."""
    try:
        if not os.path.exists(device_path):
            return False, f"Device Error: {device_path} not found or inaccessible"
        
        from .capture_backends import build_capture_cmd
        quality_filters = list(_build_ffmpeg_filters(quality, resolution))
        cmd = build_capture_cmd(device_path, output_path, quality_filters)
        
        if cmd is None:
            return False, f"Device Error: No capture backend available for {device_path}"
        
        result = subprocess.run(
            cmd,
            capture_output=True,
            timeout=config.FFMPEG_TIMEOUT,
            check=False
        )
        
        if result.returncode == 0:
            return True, None
        else:
            error_msg = result.stderr.decode('utf-8').strip() if result.stderr else "Device capture failed"
            logger.error(f"Device capture failed for {device_path}: {error_msg}")
            return False, f"Device Error: {device_path} not found or inaccessible"
        
    except subprocess.TimeoutExpired:
        logger.error(f"Device capture timed out: {device_path}")
        return False, f"Device Error: Capture timeout on {device_path}"
    except Exception as e:
        logger.error(f"Device capture error: {e}")
        return False, f"Device Error: {str(e)}"
