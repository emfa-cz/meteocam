"""
Settings API endpoints
"""
import asyncio
import os
import re
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, UploadFile, File
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask
from typing import List, Optional
from urllib.parse import urlparse
import logging

from .. import config
from ..auth import require_admin
from ..database import get_db, generate_api_key
from ..utils import get_now, to_iso
from ..services.webhook import send_test_webhook, DEFAULT_PAYLOAD_TEMPLATE
from ..services.notifications import send_test_ntfy, NTFY_DEFAULTS

router = APIRouter()
logger = logging.getLogger(__name__)


class SettingsResponse(BaseModel):
    api_key: str
    updated_at: str


class RegenerateResponse(BaseModel):
    api_key: str
    message: str


class WebhookSettings(BaseModel):
    webhook_enabled: bool = False
    webhook_url: str = ''
    webhook_payload_template: str = DEFAULT_PAYLOAD_TEMPLATE
    webhook_events: List[str] = []


class WebhookTestRequest(BaseModel):
    url: str
    payload_template: str = DEFAULT_PAYLOAD_TEMPLATE


class WebhookTestResponse(BaseModel):
    success: bool
    message: str


@router.get("/api-key", response_model=SettingsResponse)
async def get_api_key():
    """Get the current API key"""
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT value, updated_at FROM settings WHERE key = 'api_key'")
            row = cursor.fetchone()
            
            if not row:
                raise HTTPException(status_code=404, detail="API key not found")
            
            return SettingsResponse(api_key=row[0], updated_at=row[1])
    except Exception as e:
        logger.error(f"Error retrieving API key: {e}")
        raise HTTPException(status_code=500, detail="Failed to retrieve API key")


@router.get("/version")
async def get_version(request: Request):
    """Get the application version and check for updates."""
    current = request.app.version
    result = {"version": current, "latest": None, "update_available": False}

    if not config.VERSION_CHECK_ENABLED:
        return result

    # Check GitHub for latest release (non-blocking, best-effort)
    try:
        import urllib.request
        import json

        req = urllib.request.Request(
            "https://api.github.com/repos/emfa-cz/meteocam/releases/latest",
            headers={"Accept": "application/vnd.github.v3+json", "User-Agent": "meteocam"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
            latest_tag = data.get("tag_name", "").lstrip("v")
            if latest_tag:
                result["latest"] = latest_tag
                result["update_available"] = _is_newer(latest_tag, current)
                result["release_url"] = data.get("html_url", "")
    except Exception:
        pass  # Network unavailable, no releases yet, etc.

    return result


def _is_newer(latest: str, current: str) -> bool:
    """Compare semver strings. Returns True if latest > current."""
    try:
        latest_parts = [int(x) for x in latest.split(".")]
        current_parts = [int(x) for x in current.split(".")]
        return latest_parts > current_parts
    except (ValueError, AttributeError):
        return False


@router.post("/api-key/regenerate", response_model=RegenerateResponse)
async def regenerate_api_key():
    """Generate a new API key"""
    try:
        new_key = generate_api_key()
        now = to_iso(get_now())
        
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE settings SET value = ?, updated_at = ? WHERE key = 'api_key'",
                (new_key, now)
            )
            
            if cursor.rowcount == 0:
                # Insert if it doesn't exist
                cursor.execute(
                    "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                    ('api_key', new_key, now)
                )
        
        logger.info("API key regenerated")
        return RegenerateResponse(
            api_key=new_key,
            message="API key successfully regenerated"
        )
    except Exception as e:
        logger.error(f"Error regenerating API key: {e}")
        raise HTTPException(status_code=500, detail="Failed to regenerate API key")


@router.get("/naming-pattern")
async def get_naming_pattern():
    """Get default capture naming pattern."""
    from ..services.import_service import get_default_naming_pattern
    return {'naming_pattern': get_default_naming_pattern()}


@router.put("/naming-pattern")
async def update_naming_pattern(body: dict):
    """Update default capture naming pattern."""
    pattern = body.get('naming_pattern', '').strip()
    if not pattern:
        raise HTTPException(status_code=400, detail="naming_pattern must not be empty")

    from ..helpers.template_vars import validate_naming_pattern
    err = validate_naming_pattern(pattern)
    if err:
        raise HTTPException(status_code=400, detail=err)

    try:
        now = to_iso(get_now())
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                ('default_naming_pattern', pattern, now)
            )
        logger.info(f"Default naming pattern updated to: {pattern}")
        return {'naming_pattern': pattern}
    except Exception as e:
        logger.error(f"Error updating naming pattern: {e}")
        raise HTTPException(status_code=500, detail="Failed to update naming pattern")


@router.get("/webhook", response_model=WebhookSettings)
async def get_webhook_settings():
    """Get webhook notification settings"""
    defaults = {
        'webhook_enabled': 'false',
        'webhook_url': '',
        'webhook_payload_template': DEFAULT_PAYLOAD_TEMPLATE,
        'webhook_events': '',
    }
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT key, value FROM settings WHERE key IN (?, ?, ?, ?)",
                tuple(defaults.keys())
            )
            for row in cursor.fetchall():
                defaults[row[0]] = row[1]

        events_str = defaults['webhook_events']
        events_list = [e.strip() for e in events_str.split(',') if e.strip()] if events_str else []

        return WebhookSettings(
            webhook_enabled=defaults['webhook_enabled'] == 'true',
            webhook_url=defaults['webhook_url'],
            webhook_payload_template=defaults['webhook_payload_template'],
            webhook_events=events_list,
        )
    except Exception as e:
        logger.error(f"Error retrieving webhook settings: {e}")
        raise HTTPException(status_code=500, detail="Failed to retrieve webhook settings")


def _validate_webhook_url(url: str) -> bool:
    """Check that URL starts with http:// or https:// and has a hostname."""
    if not url.startswith(('http://', 'https://')):
        return False
    parsed = urlparse(url)
    return bool(parsed.hostname)


@router.put("/webhook", response_model=WebhookSettings)
async def update_webhook_settings(settings: WebhookSettings):
    """Update webhook notification settings"""
    if settings.webhook_url and not _validate_webhook_url(settings.webhook_url):
        raise HTTPException(status_code=400, detail="Webhook URL must be a valid http:// or https:// URL")

    try:
        now = to_iso(get_now())
        pairs = {
            'webhook_enabled': 'true' if settings.webhook_enabled else 'false',
            'webhook_url': settings.webhook_url,
            'webhook_payload_template': settings.webhook_payload_template,
            'webhook_events': ','.join(settings.webhook_events),
        }
        with get_db() as conn:
            cursor = conn.cursor()
            for key, value in pairs.items():
                cursor.execute(
                    "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = ?, updated_at = ?",
                    (key, value, now, value, now)
                )

        logger.info("Webhook settings updated")
        return settings
    except Exception as e:
        logger.error(f"Error updating webhook settings: {e}")
        raise HTTPException(status_code=500, detail="Failed to update webhook settings")


@router.post("/webhook/test", response_model=WebhookTestResponse)
async def test_webhook(request: WebhookTestRequest):
    """Send a test webhook notification"""
    if not request.url:
        return WebhookTestResponse(success=False, message="Webhook URL is required")

    if not _validate_webhook_url(request.url):
        return WebhookTestResponse(success=False, message="Webhook URL must be a valid http:// or https:// URL")

    # send_test_webhook() makes a blocking HTTP call (up to a 10s timeout).
    # Offload to a worker thread so it can't stall the asyncio event loop
    # for every other request while a webhook test is in flight.
    success, message = await asyncio.to_thread(send_test_webhook, request.url, request.payload_template)
    return WebhookTestResponse(success=success, message=message)


# ---------------------------------------------------------------------------
# ntfy notifications
# ---------------------------------------------------------------------------

class NtfySettings(BaseModel):
    ntfy_enabled: bool = False
    ntfy_server: str = NTFY_DEFAULTS['ntfy_server']
    ntfy_topic: str = ''
    ntfy_token: str = ''


@router.get("/ntfy", response_model=NtfySettings)
async def get_ntfy_settings():
    """Get ntfy notification settings"""
    values = dict(NTFY_DEFAULTS)
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT key, value FROM settings WHERE key IN (?, ?, ?, ?)",
                tuple(NTFY_DEFAULTS.keys())
            )
            for row in cursor.fetchall():
                values[row[0]] = row[1]
        return NtfySettings(
            ntfy_enabled=values['ntfy_enabled'] == 'true',
            ntfy_server=values['ntfy_server'] or NTFY_DEFAULTS['ntfy_server'],
            ntfy_topic=values['ntfy_topic'],
            ntfy_token=values['ntfy_token'],
        )
    except Exception as e:
        logger.error(f"Error retrieving ntfy settings: {e}")
        raise HTTPException(status_code=500, detail="Failed to retrieve ntfy settings")


@router.put("/ntfy", response_model=NtfySettings)
async def update_ntfy_settings(settings: NtfySettings):
    """Update ntfy notification settings"""
    if settings.ntfy_server and not _validate_webhook_url(settings.ntfy_server):
        raise HTTPException(status_code=400, detail="ntfy server must be a valid http:// or https:// URL")

    try:
        now = to_iso(get_now())
        pairs = {
            'ntfy_enabled': 'true' if settings.ntfy_enabled else 'false',
            'ntfy_server': settings.ntfy_server or NTFY_DEFAULTS['ntfy_server'],
            'ntfy_topic': settings.ntfy_topic,
            'ntfy_token': settings.ntfy_token,
        }
        with get_db() as conn:
            cursor = conn.cursor()
            for key, value in pairs.items():
                cursor.execute(
                    "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = ?, updated_at = ?",
                    (key, value, now, value, now)
                )
        logger.info("ntfy settings updated")
        return settings
    except Exception as e:
        logger.error(f"Error updating ntfy settings: {e}")
        raise HTTPException(status_code=500, detail="Failed to update ntfy settings")


class NtfyTestRequest(BaseModel):
    server: str = NTFY_DEFAULTS['ntfy_server']
    topic: str = ''
    token: str = ''


@router.post("/ntfy/test", response_model=WebhookTestResponse)
async def test_ntfy(request: NtfyTestRequest):
    """Send a test notification through ntfy"""
    if request.server and not _validate_webhook_url(request.server):
        return WebhookTestResponse(success=False, message="Server must be a valid http:// or https:// URL")
    if not request.topic.strip():
        return WebhookTestResponse(success=False, message="Topic is required")

    success, message = await asyncio.to_thread(
        send_test_ntfy, request.server, request.topic, request.token
    )
    return WebhookTestResponse(success=success, message=message)


# ---------------------------------------------------------------------------
# Sunsethue sunrise/sunset quality forecasts (overlay variables)
# ---------------------------------------------------------------------------

class SunsethueSettings(BaseModel):
    api_key: str = ''


@router.get("/sunsethue", response_model=SunsethueSettings)
async def get_sunsethue_settings():
    """The stored Sunsethue API key (empty when unset)."""
    from ..services.sunsethue import get_api_key
    return SunsethueSettings(api_key=get_api_key())


@router.put("/sunsethue", response_model=SunsethueSettings)
async def update_sunsethue_settings(settings: SunsethueSettings):
    """Store the Sunsethue API key used for the sunset/sunrise overlay variables."""
    from ..services.sunsethue import set_api_key
    key = settings.api_key.strip()
    set_api_key(key)
    logger.info("Sunsethue API key %s", "updated" if key else "cleared")
    return SunsethueSettings(api_key=key)


class SunsethueTestRequest(BaseModel):
    api_key: str = ''


@router.post("/sunsethue/test", response_model=WebhookTestResponse)
async def test_sunsethue(request: SunsethueTestRequest):
    """Validate a Sunsethue API key with a lightweight request."""
    from ..services import sunsethue
    success, message = await asyncio.to_thread(sunsethue.test_api_key, request.api_key)
    return WebhookTestResponse(success=success, message=message)


# ---------------------------------------------------------------------------
# YouTube upload (OAuth 2.0 refresh-token credentials)
# ---------------------------------------------------------------------------

class YouTubeSettings(BaseModel):
    client_id: str = ''
    client_secret: str = ''
    refresh_token: str = ''
    configured: bool = False


@router.get("/youtube", response_model=YouTubeSettings)
async def get_youtube_settings():
    """The stored YouTube OAuth credentials (empty when unset)."""
    from ..services.youtube_upload import get_credentials
    credentials = get_credentials()
    return YouTubeSettings(
        client_id=credentials.get('client_id', ''),
        client_secret=credentials.get('client_secret', ''),
        refresh_token=credentials.get('refresh_token', ''),
        configured=all(credentials.get(k, '').strip() for k in ('client_id', 'client_secret', 'refresh_token')),
    )


@router.put("/youtube", response_model=YouTubeSettings)
async def update_youtube_settings(settings: YouTubeSettings):
    """Store the global YouTube OAuth credentials used for auto-uploads."""
    from ..services.youtube_upload import set_credentials
    set_credentials(settings.client_id, settings.client_secret, settings.refresh_token)
    logger.info("YouTube OAuth credentials %s",
                "updated" if all((settings.client_id, settings.client_secret, settings.refresh_token)) else "partially cleared")
    return YouTubeSettings(
        client_id=settings.client_id.strip(),
        client_secret=settings.client_secret.strip(),
        refresh_token=settings.refresh_token.strip(),
        configured=all((settings.client_id.strip(), settings.client_secret.strip(), settings.refresh_token.strip())),
    )


class YouTubeTestRequest(BaseModel):
    client_id: str = ''
    client_secret: str = ''
    refresh_token: str = ''


@router.post("/youtube/test", response_model=WebhookTestResponse)
async def test_youtube(request: YouTubeTestRequest):
    """Validate YouTube OAuth credentials and report the connected channel."""
    from ..services.youtube_upload import test_credentials
    success, message = await asyncio.to_thread(
        test_credentials, request.client_id, request.client_secret, request.refresh_token
    )
    return WebhookTestResponse(success=success, message=message)


# ---------------------------------------------------------------------------
# YouTube live-stream cookies (the "Sign in to confirm you're not a bot" fix)
# ---------------------------------------------------------------------------

class YouTubeCookieSettings(BaseModel):
    configured: bool = False
    cookie_count: int = 0
    youtube_cookie_count: int = 0
    login_cookie_count: int = 0
    updated_at: Optional[str] = None
    path: str = ''
    message: str = ''


class YouTubeCookieUpload(BaseModel):
    cookies: str = ''


@router.get("/youtube-cookies", response_model=YouTubeCookieSettings)
async def get_youtube_cookies():
    """Cookie status for YouTube live-stream resolution (contents are never returned)."""
    from ..services import youtube
    return YouTubeCookieSettings(**await asyncio.to_thread(youtube.cookie_status))


@router.put("/youtube-cookies", response_model=YouTubeCookieSettings)
async def update_youtube_cookies(settings: YouTubeCookieUpload):
    """Store a Netscape cookies.txt used by yt-dlp to pass YouTube's bot check."""
    from ..services import youtube
    try:
        status = await asyncio.to_thread(youtube.save_cookies, settings.cookies)
    except youtube.YouTubeCookieError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return YouTubeCookieSettings(**status)


@router.delete("/youtube-cookies", response_model=YouTubeCookieSettings)
async def delete_youtube_cookies():
    """Remove the stored cookies file; anonymous resolution resumes."""
    from ..services import youtube
    try:
        await asyncio.to_thread(youtube.clear_cookies)
    except youtube.YouTubeCookieError as e:
        raise HTTPException(status_code=500, detail=str(e))
    return YouTubeCookieSettings(**await asyncio.to_thread(youtube.cookie_status))


# ---------------------------------------------------------------------------
# Weather units (metric / imperial)
# ---------------------------------------------------------------------------

class WeatherSettings(BaseModel):
    units: str = 'metric'


@router.get("/weather", response_model=WeatherSettings)
async def get_weather_settings():
    """The unit system used for weather overlay variables ('metric'/'imperial')."""
    from ..services.weather import get_units
    return WeatherSettings(units=get_units())


@router.put("/weather", response_model=WeatherSettings)
async def update_weather_settings(settings: WeatherSettings):
    """Choose the unit system stored with each new capture and shown in overlays."""
    from ..services.weather import set_units, VALID_UNITS
    units = (settings.units or '').strip().lower()
    if units not in VALID_UNITS:
        raise HTTPException(status_code=400, detail="Units must be 'metric' or 'imperial'")
    set_units(units)
    logger.info(f"Weather units set to {units}")
    return WeatherSettings(units=units)


# ---------------------------------------------------------------------------
# Custom watermark images (used by the overlay watermark editor)
# ---------------------------------------------------------------------------

WATERMARK_DIR = config.DATA_DIR / "watermarks"
_WATERMARK_NAME_RE = re.compile(r"^[a-f0-9]{16}\.png$")


@router.post("/watermark")
async def upload_watermark(file: UploadFile = File(...)):
    """Upload a custom watermark image; stored as PNG under data/watermarks/."""
    from io import BytesIO
    from PIL import Image as PILImage
    import secrets as _secrets

    if (file.content_type or "") not in ("image/png", "image/jpeg", "image/webp"):
        raise HTTPException(status_code=400, detail="Image must be PNG, JPEG or WebP")
    data = await file.read()
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Image must be 5 MB or smaller")
    try:
        PILImage.open(BytesIO(data)).verify()
        img = PILImage.open(BytesIO(data)).convert("RGBA")
    except Exception:
        raise HTTPException(status_code=400, detail="Not a valid image file")

    if img.width > 2000:
        ratio = 2000 / img.width
        img = img.resize((2000, max(1, round(img.height * ratio))), PILImage.LANCZOS)

    WATERMARK_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{_secrets.token_hex(8)}.png"
    img.save(WATERMARK_DIR / filename, "PNG", optimize=True)
    logger.info(f"Watermark image uploaded: {filename} ({img.width}x{img.height})")
    return {"filename": filename}


@router.get("/watermark/{filename}")
async def get_watermark(filename: str):
    """Serve an uploaded watermark image (overlay editor preview)."""
    if not _WATERMARK_NAME_RE.match(filename):
        raise HTTPException(status_code=404, detail="Not found")
    path = WATERMARK_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path, media_type="image/png")


# ---------------------------------------------------------------------------
# Storage guard (minimum free disk space) and backup/restore
# ---------------------------------------------------------------------------

class StorageGuardSettings(BaseModel):
    min_free_gb: float = 0.0


@router.get("/storage-guard", response_model=StorageGuardSettings)
async def get_storage_guard():
    """Minimum free disk space before capturing is paused (0 = disabled)."""
    from ..services.disk_guard import get_min_free_gb
    return StorageGuardSettings(min_free_gb=get_min_free_gb())


@router.put("/storage-guard", response_model=StorageGuardSettings)
async def update_storage_guard(settings: StorageGuardSettings):
    if settings.min_free_gb < 0:
        raise HTTPException(status_code=400, detail="Minimum free space cannot be negative")
    from ..services.disk_guard import set_min_free_gb
    set_min_free_gb(float(settings.min_free_gb))
    logger.info(f"Storage guard set to {settings.min_free_gb:.1f} GB minimum free space")
    return settings


@router.get("/backup")
async def download_backup(background_tasks: BackgroundTasks):
    """Stream a backup ZIP (database + uploaded watermarks + manifest)."""
    from ..services.backup import build_backup_zip
    import shutil

    zip_path, tmp_dir = await asyncio.to_thread(build_backup_zip)
    return FileResponse(
        zip_path,
        filename=os.path.basename(zip_path),
        media_type="application/zip",
        background=BackgroundTask(shutil.rmtree, tmp_dir, ignore_errors=True),
    )


@router.post("/restore")
async def restore_backup(file: UploadFile = File(...)):
    """Restore the database (and watermarks) from a backup ZIP."""
    import tempfile
    from ..services.backup import restore_from_zip

    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="A backup ZIP file is required")
    data = await file.read()
    if len(data) > 2 * 1024 ** 3:
        raise HTTPException(status_code=413, detail="Backup file is too large (2 GB max)")

    fd, tmp_path = tempfile.mkstemp(prefix="meteocam_restore_upload_", suffix=".zip")
    os.close(fd)
    try:
        with open(tmp_path, "wb") as handle:
            handle.write(data)
        result = await asyncio.to_thread(restore_from_zip, tmp_path)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Restore failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Restore failed")
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass

    return {
        **result,
        "message": "Backup restored. Restart the app to apply it everywhere; "
                   "all sessions were replaced by the backup's.",
    }


# ---------------------------------------------------------------------------
# User accounts (admin only — viewers are read-only everywhere)
# ---------------------------------------------------------------------------

class UserCreateRequest(BaseModel):
    username: str
    password: str
    role: str = 'viewer'


class UserRoleRequest(BaseModel):
    role: str


class UserPasswordRequest(BaseModel):
    new_password: str


class UserResponse(BaseModel):
    id: int
    username: str
    role: str
    created_at: str


class MessageResponse(BaseModel):
    success: bool = True
    message: str


@router.get("/users", response_model=List[UserResponse], dependencies=[Depends(require_admin)])
async def list_users_endpoint():
    """List user accounts (admin only)."""
    from .. import auth
    return auth.list_users()


@router.post("/users", response_model=UserResponse, status_code=201)
async def create_user_endpoint(payload: UserCreateRequest):
    """Create a user account ('admin' or read-only 'viewer')."""
    from .. import auth
    try:
        user = auth.create_user(payload.username, payload.password, payload.role)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    logger.info(f"User '{user['username']}' created with role '{user['role']}'")
    return user


@router.patch("/users/{user_id}", response_model=UserResponse)
async def update_user_endpoint(user_id: int, payload: UserRoleRequest):
    """Change a user's role. The last remaining admin cannot be demoted."""
    from .. import auth
    try:
        user = auth.update_user_role(user_id, payload.role)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    logger.info(f"User '{user['username']}' role set to '{user['role']}'")
    return user


@router.delete("/users/{user_id}", status_code=204)
async def delete_user_endpoint(user_id: int, request: Request):
    """Delete a user account. You cannot delete yourself, nor the last admin."""
    from .. import auth
    current = auth.get_session_user(request)
    if current and current.get("id") == user_id:
        raise HTTPException(status_code=400, detail="You cannot delete your own account")
    try:
        auth.delete_user(user_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    logger.info(f"User {user_id} deleted")


@router.post("/users/{user_id}/password", response_model=MessageResponse)
async def reset_user_password_endpoint(user_id: int, payload: UserPasswordRequest):
    """Set a new password for another user (signs that user out everywhere)."""
    from .. import auth
    if len(payload.new_password) < auth.MIN_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"Password must be at least {auth.MIN_PASSWORD_LENGTH} characters",
        )
    if len(payload.new_password) > auth.MAX_PASSWORD_LENGTH:
        raise HTTPException(status_code=400, detail="Password is too long")
    user = auth.get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    auth.update_user_password(user_id, payload.new_password)
    auth.revoke_user_sessions(user_id)
    logger.info(f"Password reset for user '{user['username']}'")
    return MessageResponse(message=f"Password updated for {user['username']}")

