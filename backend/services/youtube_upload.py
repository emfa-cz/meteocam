"""Upload completed timelapses to YouTube using OAuth 2.0.

The YouTube Data API does not accept a plain API key for uploads. Meteocam
stores one OAuth client ID, client secret and long-lived refresh token in
Settings, exchanges the refresh token for short-lived access tokens, and uses
resumable uploads so large timelapses do not have to fit in memory.

Uploads run on a small serial worker queue. The auto-build worker only marks a
video as pending and continues; YouTube/network time never holds up subsequent
renders.
"""
import hashlib
import json
import logging
import os
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional, Tuple

from ..database import get_db, dict_from_row
from ..helpers.file_helpers import resolve_video_path
from ..helpers.youtube_templates import (
    DEFAULT_YOUTUBE_CATEGORY_ID,
    DEFAULT_YOUTUBE_DESCRIPTION_TEMPLATE,
    DEFAULT_YOUTUBE_PRIVACY_STATUS,
    DEFAULT_YOUTUBE_TITLE_TEMPLATE,
    build_youtube_template_vars,
    render_youtube_template,
)
from ..utils import get_now, to_iso
from .event_service import add_event
from .notifications import send_event

logger = logging.getLogger(__name__)

TOKEN_URL = "https://oauth2.googleapis.com/token"
API_BASE = "https://www.googleapis.com/youtube/v3"
UPLOAD_BASE = "https://www.googleapis.com/upload/youtube/v3"
UPLOAD_CHUNK_SIZE = 8 * 1024 * 1024  # 8 MiB, a multiple of the required 256 KiB
_HTTP_TIMEOUT = 120

_SETTING_KEYS = {
    "client_id": "youtube_client_id",
    "client_secret": "youtube_client_secret",
    "refresh_token": "youtube_refresh_token",
}

_upload_queue: "queue.Queue[Optional[int]]" = queue.Queue()
_worker_lock = threading.Lock()
_worker_thread: Optional[threading.Thread] = None
_token_lock = threading.Lock()
_token_cache: Dict[str, Any] = {}


class YouTubeUploadError(RuntimeError):
    """A user-facing YouTube/OAuth/upload error."""


# ---------------------------------------------------------------------------
# Stored OAuth credentials
# ---------------------------------------------------------------------------

def get_credentials() -> Dict[str, str]:
    """Return the stored OAuth client ID, client secret and refresh token."""
    credentials = {name: "" for name in _SETTING_KEYS}
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT key, value FROM settings WHERE key IN (?, ?, ?)",
            tuple(_SETTING_KEYS.values()),
        )
        for key, value in cursor.fetchall():
            for name, setting_key in _SETTING_KEYS.items():
                if key == setting_key:
                    credentials[name] = value or ""
                    break
    return credentials


def set_credentials(client_id: str, client_secret: str, refresh_token: str) -> None:
    """Persist the global YouTube OAuth credentials."""
    values = {
        "youtube_client_id": client_id.strip(),
        "youtube_client_secret": client_secret.strip(),
        "youtube_refresh_token": refresh_token.strip(),
    }
    now = to_iso(get_now())
    with get_db() as conn:
        cursor = conn.cursor()
        for key, value in values.items():
            cursor.execute(
                "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (key, value, now),
            )
    with _token_lock:
        _token_cache.clear()
    logger.info("YouTube OAuth credentials updated")


def is_configured() -> bool:
    credentials = get_credentials()
    return all(credentials.get(name, "").strip() for name in _SETTING_KEYS)


# ---------------------------------------------------------------------------
# HTTP + OAuth helpers (stdlib only)
# ---------------------------------------------------------------------------

def _extract_error_code(body: bytes) -> str:
    text = (body or b"").decode("utf-8", errors="replace").strip()
    try:
        payload = json.loads(text) if text else {}
    except (ValueError, TypeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    if isinstance(error, str):
        return error.strip()
    if isinstance(error, dict):
        for key in ("status", "reason"):
            value = error.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _extract_google_error(body: bytes, fallback: str) -> str:
    text = (body or b"").decode("utf-8", errors="replace").strip()
    try:
        payload = json.loads(text) if text else {}
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict):
            message = error.get("message") or error.get("error_description")
            if message:
                return str(message)
        if isinstance(error, str):
            description = payload.get("error_description") if isinstance(payload, dict) else None
            return f"{error}: {description}" if description else error
        if isinstance(payload, dict) and payload.get("message"):
            return str(payload["message"])
    except (ValueError, TypeError):
        pass
    return text[:500] if text else fallback


def _request(
    url: str,
    method: str = "GET",
    data: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = _HTTP_TIMEOUT,
) -> Tuple[int, bytes, Any]:
    """Perform one HTTP request and return (status, body, headers).

    HTTP error statuses are returned rather than raised so resumable-upload
    308 responses can be handled by the caller. Network errors become a short
    user-facing exception.
    """
    request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers
    except urllib.error.URLError as error:
        raise YouTubeUploadError(f"Could not reach Google/YouTube: {error.reason}") from error
    except TimeoutError as error:
        raise YouTubeUploadError("The request to Google/YouTube timed out") from error


def _json_request(
    url: str,
    access_token: str,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
) -> Tuple[int, Dict[str, Any]]:
    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json; charset=UTF-8"
        data = json.dumps(payload).encode("utf-8")
    status, body, _ = _request(url, method=method, data=data, headers=headers)
    try:
        parsed = json.loads(body.decode("utf-8")) if body else {}
    except (ValueError, UnicodeDecodeError):
        parsed = {}
    return status, parsed


def _exchange_refresh_token(credentials: Dict[str, str]) -> Tuple[str, int]:
    missing = [name.replace("_", " ") for name in _SETTING_KEYS if not credentials.get(name, "").strip()]
    if missing:
        raise YouTubeUploadError(
            "YouTube OAuth credentials are incomplete. Configure client ID, client secret "
            "and refresh token in Settings > YouTube Upload."
        )

    form = urllib.parse.urlencode({
        "client_id": credentials["client_id"],
        "client_secret": credentials["client_secret"],
        "refresh_token": credentials["refresh_token"],
        "grant_type": "refresh_token",
    }).encode("ascii")
    status, body, _ = _request(
        TOKEN_URL,
        method="POST",
        data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    if status != 200:
        error_code = _extract_error_code(body)
        detail = _extract_google_error(body, "invalid or expired refresh token")
        if error_code == "invalid_client":
            # Google returns 401 invalid_client for a wrong/rotated client secret.
            raise YouTubeUploadError(
                f"Google rejected the OAuth client credentials (HTTP {status}): {detail}. "
                "Check that the Client ID and Client secret belong to the same OAuth "
                "client and that the secret has not been rotated."
            )
        if error_code == "unauthorized_client":
            # The client pair is valid, but the refresh token was issued for a
            # different OAuth client (commonly Playground's own credentials).
            raise YouTubeUploadError(
                f"Google rejected the refresh token for this OAuth client (HTTP {status}): "
                f"{detail}. Generate a new refresh token with this exact Client ID and "
                "Client secret; in OAuth Playground, tick 'Use your own OAuth credentials'."
            )
        if error_code == "invalid_grant":
            raise YouTubeUploadError(
                f"OAuth token refresh failed (HTTP {status}): {detail}. The refresh "
                "token is expired, revoked or was issued for a different OAuth "
                "client. Google expires refresh tokens after 7 days while the OAuth "
                "app is in 'Testing' mode, so publish the app (OAuth consent screen "
                "-> Publish app / In production) before generating a new refresh token."
            )
        if status == 401:
            raise YouTubeUploadError(
                f"Google rejected the OAuth credentials (HTTP {status}): {detail}. "
                "Check the Client ID, Client secret and that the refresh token was "
                "generated with this exact OAuth client."
            )
        raise YouTubeUploadError(
            f"OAuth token refresh failed (HTTP {status}): {detail}"
        )
    try:
        payload = json.loads(body.decode("utf-8"))
        token = payload["access_token"]
        expires_in = int(payload.get("expires_in", 3600))
    except (ValueError, KeyError, TypeError) as error:
        raise YouTubeUploadError("Google returned an invalid OAuth token response") from error
    return token, expires_in


def _credential_fingerprint(credentials: Dict[str, str]) -> str:
    raw = "\0".join(credentials.get(name, "") for name in _SETTING_KEYS)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _get_access_token(credentials: Dict[str, str]) -> str:
    """Get a cached access token, refreshing it shortly before it expires."""
    fingerprint = _credential_fingerprint(credentials)
    now = time.time()
    with _token_lock:
        if (
            _token_cache.get("fingerprint") == fingerprint
            and _token_cache.get("expires_at", 0) > now + 60
        ):
            return _token_cache["access_token"]
        token, expires_in = _exchange_refresh_token(credentials)
        _token_cache.update({
            "fingerprint": fingerprint,
            "access_token": token,
            "expires_at": now + max(60, expires_in),
        })
        return token


def test_credentials(client_id: str, client_secret: str, refresh_token: str) -> Tuple[bool, str]:
    """Validate OAuth credentials and report the connected YouTube channel."""
    credentials = {
        "client_id": client_id.strip(),
        "client_secret": client_secret.strip(),
        "refresh_token": refresh_token.strip(),
    }
    try:
        token, _ = _exchange_refresh_token(credentials)
        status, payload = _json_request(
            f"{API_BASE}/channels?part=snippet&mine=true",
            token,
        )
        if status != 200:
            message = payload.get("error", {}).get("message") if isinstance(payload, dict) else None
            if status in (401, 403):
                return False, message or (
                    "The token is valid, but it does not have permission to read the YouTube "
                    "channel. Grant the https://www.googleapis.com/auth/youtube scope when "
                    "creating the refresh token."
                )
            return False, message or f"YouTube returned HTTP {status}"
        items = payload.get("items") or []
        if items:
            title = items[0].get("snippet", {}).get("title") or "your channel"
            return True, f"Connected successfully to YouTube channel: {title}"
        return True, "OAuth is valid, but this Google account has no YouTube channel yet."
    except YouTubeUploadError as error:
        return False, str(error)
    except Exception as error:  # defensive: settings test should never crash
        logger.error("YouTube credential test failed: %s", error, exc_info=True)
        return False, str(error)


# ---------------------------------------------------------------------------
# Metadata + upload implementation
# ---------------------------------------------------------------------------

def _load_video_and_job(video_id: int) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    with get_db() as conn:
        cursor = conn.cursor()
        row = cursor.execute("SELECT * FROM processed_videos WHERE id = ?", (video_id,)).fetchone()
        if not row:
            raise YouTubeUploadError("Video not found")
        video = dict_from_row(row)
        job = {}
        if video.get("job_id"):
            job_row = cursor.execute("SELECT * FROM jobs WHERE id = ?", (video["job_id"],)).fetchone()
            if job_row:
                job = dict_from_row(job_row)
    return video, job


def _parse_tags(raw: str) -> list[str]:
    """Convert comma/newline-separated tags to YouTube's bounded tag list."""
    tags = []
    seen = set()
    total_length = 0
    for part in (raw or "").replace("\n", ",").split(","):
        tag = part.strip()
        if not tag or tag.casefold() in seen:
            continue
        # YouTube limits the combined tags string to about 500 characters.
        added = len(tag) + (1 if tags else 0)
        if total_length + added > 500:
            break
        tags.append(tag[:100])
        seen.add(tag.casefold())
        total_length += added
    return tags


def _build_metadata(job: Dict[str, Any], video: Dict[str, Any]) -> Dict[str, Any]:
    settings = build_upload_settings(video, job)
    title = settings["title"].strip()
    if not title:
        raise YouTubeUploadError("The YouTube title is empty")
    # YouTube enforces these limits; trim safely so a long title does not
    # turn an otherwise valid scheduled upload into a permanent failure.
    title = title[:100]
    description = settings["description"][:5000]

    privacy = settings["privacy_status"]
    if privacy not in ("public", "unlisted", "private"):
        raise YouTubeUploadError(f"Invalid YouTube privacy status: {privacy}")
    category = settings["category_id"]

    metadata = {
        "snippet": {
            "title": title,
            "description": description,
            "categoryId": category,
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": bool(settings["made_for_kids"]),
        },
    }
    tags = _parse_tags(settings["tags"])
    if tags:
        metadata["snippet"]["tags"] = tags
    return metadata


def build_upload_settings(video: Dict[str, Any], job: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve the effective YouTube metadata for a video.

    Per-video overrides (saved from the video detail page) win; otherwise the
    job's auto-upload configuration is used, and title/description templates
    are rendered with the same variables as an automatic upload. Finally the
    global defaults apply. The result is also what the detail page pre-fills,
    so a manual upload matches the job's settings.
    """
    video = dict(video or {})
    job = dict(job or {})
    variables = build_youtube_template_vars(job, video)

    def override(column: str) -> Optional[str]:
        value = video.get(column)
        if value is None:
            return None
        value = str(value)
        return value if value.strip() else None

    title = override("youtube_title")
    if title is None:
        title = render_youtube_template(
            job.get("youtube_title_template") or DEFAULT_YOUTUBE_TITLE_TEMPLATE,
            variables,
        ).strip()

    description = override("youtube_description")
    if description is None:
        template = job.get("youtube_description_template")
        if template is None:
            template = DEFAULT_YOUTUBE_DESCRIPTION_TEMPLATE
        description = render_youtube_template(template, variables)

    privacy = override("youtube_privacy_status") or (
        job.get("youtube_privacy_status") or DEFAULT_YOUTUBE_PRIVACY_STATUS
    )
    category = override("youtube_category_id") or (
        job.get("youtube_category_id") or DEFAULT_YOUTUBE_CATEGORY_ID
    )
    tags = override("youtube_tags")
    if tags is None:
        tags = job.get("youtube_tags") or ""
    playlist_id = override("youtube_playlist_id")
    if playlist_id is None:
        playlist_id = job.get("youtube_playlist_id") or ""

    made_for_kids = video.get("youtube_made_for_kids")
    if made_for_kids is None:
        made_for_kids = bool(job.get("youtube_made_for_kids"))
    else:
        made_for_kids = bool(made_for_kids)

    upload_thumbnail = video.get("youtube_upload_thumbnail")
    if upload_thumbnail is None:
        upload_thumbnail = bool(job.get("youtube_upload_thumbnail", 1))
    else:
        upload_thumbnail = bool(upload_thumbnail)

    return {
        "title": title or "",
        "description": description or "",
        "privacy_status": (privacy or DEFAULT_YOUTUBE_PRIVACY_STATUS).strip(),
        "category_id": (category or DEFAULT_YOUTUBE_CATEGORY_ID).strip(),
        "tags": tags,
        "playlist_id": (playlist_id or "").strip(),
        "made_for_kids": made_for_kids,
        "upload_thumbnail": upload_thumbnail,
    }


def _initiate_resumable_upload(video_path: str, metadata: Dict[str, Any], access_token: str) -> str:
    file_size = os.path.getsize(video_path)
    body = json.dumps(metadata).encode("utf-8")
    url = f"{UPLOAD_BASE}/videos?uploadType=resumable&part=snippet,status"
    status, response_body, headers = _request(
        url,
        method="POST",
        data=body,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(file_size),
            "X-Upload-Content-Type": "video/mp4",
        },
    )
    if status not in (200, 201):
        raise YouTubeUploadError(
            f"Could not start the YouTube upload (HTTP {status}): "
            f"{_extract_google_error(response_body, 'resumable upload was rejected')}"
        )
    location = headers.get("Location") if headers else None
    if not location:
        raise YouTubeUploadError("YouTube did not return a resumable upload URL")
    return location


def _upload_file_chunks(video_path: str, upload_url: str) -> Dict[str, Any]:
    file_size = os.path.getsize(video_path)
    if file_size <= 0:
        raise YouTubeUploadError("The video file is empty")

    offset = 0
    with open(video_path, "rb") as handle:
        while offset < file_size:
            handle.seek(offset)
            chunk = handle.read(min(UPLOAD_CHUNK_SIZE, file_size - offset))
            end = offset + len(chunk) - 1
            status, body, headers = _request(
                upload_url,
                method="PUT",
                data=chunk,
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {offset}-{end}/{file_size}",
                },
            )
            if status == 308:  # Resume Incomplete — continue with the next chunk
                range_header = headers.get("Range", "") if headers else ""
                if range_header.startswith("bytes=0-"):
                    try:
                        offset = int(range_header.split("-", 1)[1]) + 1
                        continue
                    except ValueError:
                        pass
                offset = end + 1
                continue
            if status in (200, 201):
                try:
                    result = json.loads(body.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as error:
                    raise YouTubeUploadError("YouTube returned an invalid upload response") from error
                if not result.get("id"):
                    raise YouTubeUploadError("YouTube completed the upload without returning a video ID")
                return result
            raise YouTubeUploadError(
                f"YouTube upload failed (HTTP {status}): "
                f"{_extract_google_error(body, 'video data was rejected')}"
            )
    raise YouTubeUploadError("YouTube did not confirm the completed upload")


def _upload_thumbnail(video: Dict[str, Any], youtube_id: str, access_token: str) -> Optional[str]:
    thumbnail_path = video.get("thumbnail_path")
    if not thumbnail_path:
        return None
    absolute_path = resolve_video_path(thumbnail_path)
    if not os.path.isfile(absolute_path):
        return None
    try:
        with open(absolute_path, "rb") as handle:
            image = handle.read()
        content_type = "image/jpeg"
        if absolute_path.lower().endswith(".webp"):
            # The YouTube thumbnails endpoint expects JPEG/PNG, so transcode
            # the WebP thumbnail before uploading it.
            import io
            from PIL import Image
            with Image.open(io.BytesIO(image)) as thumb:
                if thumb.mode not in ("RGB", "L"):
                    thumb = thumb.convert("RGB")
                buffer = io.BytesIO()
                thumb.save(buffer, format="JPEG", quality=90)
                image = buffer.getvalue()
        status, body, _ = _request(
            f"{UPLOAD_BASE}/thumbnails/set?videoId={urllib.parse.quote(youtube_id)}&uploadType=media",
            method="POST",
            data=image,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": content_type,
            },
        )
        if status not in (200, 201):
            return _extract_google_error(body, f"HTTP {status}")
    except Exception as error:
        return str(error)
    return None


def _add_to_playlist(playlist_id: str, youtube_id: str, access_token: str) -> Optional[str]:
    if not playlist_id.strip():
        return None
    payload = {
        "snippet": {
            "playlistId": playlist_id.strip(),
            "resourceId": {"kind": "youtube#video", "videoId": youtube_id},
        }
    }
    status, response = _json_request(
        f"{API_BASE}/playlistItems?part=snippet",
        access_token,
        method="POST",
        payload=payload,
    )
    if status not in (200, 201):
        message = response.get("error", {}).get("message") if isinstance(response, dict) else None
        return message or f"HTTP {status}"
    return None


def _set_upload_state(video_id: int, status: str, **fields: Any) -> None:
    assignments = ["youtube_upload_status = ?"]
    values = [status]
    for field, value in fields.items():
        assignments.append(f"{field} = ?")
        values.append(value)
    values.append(video_id)
    with get_db() as conn:
        conn.execute(
            f"UPDATE processed_videos SET {', '.join(assignments)} WHERE id = ?",
            values,
        )


def _perform_upload(video_id: int) -> None:
    video, job = _load_video_and_job(video_id)
    job_name = job.get("name") or video.get("job_name") or video.get("name") or f"video {video_id}"
    job_id = video.get("job_id") or 0
    try:
        if video.get("status") != "completed":
            raise YouTubeUploadError("Only completed timelapse videos can be uploaded")
        if video.get("youtube_upload_status") == "completed" and video.get("youtube_video_id"):
            logger.info("Video %s is already uploaded to YouTube; skipping", video_id)
            return

        video_path = resolve_video_path(video.get("file_path") or "")
        if not os.path.isfile(video_path):
            raise YouTubeUploadError("The video file no longer exists on disk")

        credentials = get_credentials()
        settings = build_upload_settings(video, job)
        metadata = _build_metadata(job, video)
        _set_upload_state(video_id, "uploading", youtube_upload_error=None)
        access_token = _get_access_token(credentials)
        upload_url = _initiate_resumable_upload(video_path, metadata, access_token)
        result = _upload_file_chunks(video_path, upload_url)
        youtube_id = result["id"]

        warnings = []
        if settings["upload_thumbnail"]:
            warning = _upload_thumbnail(video, youtube_id, access_token)
            if warning:
                warnings.append(f"thumbnail: {warning}")
                logger.warning("Video %s uploaded, but thumbnail upload failed: %s", video_id, warning)
        playlist_warning = _add_to_playlist(settings["playlist_id"], youtube_id, access_token)
        if playlist_warning:
            warnings.append(f"playlist: {playlist_warning}")
            logger.warning("Video %s uploaded, but adding it to the playlist failed: %s", video_id, playlist_warning)

        uploaded_at = to_iso(get_now())
        warning_text = "; ".join(warnings)[:1000] if warnings else None
        _set_upload_state(
            video_id,
            "completed",
            youtube_video_id=youtube_id,
            youtube_uploaded_at=uploaded_at,
            youtube_upload_error=warning_text,
        )
        url = f"https://youtu.be/{youtube_id}"
        logger.info("Video %s uploaded to YouTube: %s", video_id, url)
        add_event(
            f"Video '{video.get('name')}' uploaded to YouTube: {url}",
            "video",
            {"video_id": video_id, "job_id": video.get("job_id"), "youtube_id": youtube_id, "url": url},
        )
        send_event("youtube_upload_completed", job_name, job_id, detail=url)
    except Exception as error:
        message = str(error) or error.__class__.__name__
        logger.error("YouTube upload failed for video %s: %s", video_id, message, exc_info=True)
        _set_upload_state(video_id, "failed", youtube_upload_error=message[:1000])
        add_event(
            f"YouTube upload failed for '{video.get('name')}': {message[:200]}",
            "video",
            {"video_id": video_id, "job_id": video.get("job_id"), "error": message[:1000]},
        )
        send_event("youtube_upload_failed", job_name, job_id, error_message=message[:1000])


# ---------------------------------------------------------------------------
# Serial upload queue
# ---------------------------------------------------------------------------

def _ensure_worker() -> None:
    global _worker_thread
    with _worker_lock:
        if _worker_thread is not None and _worker_thread.is_alive():
            return
        _worker_thread = threading.Thread(
            target=_upload_worker,
            name="youtube-upload-worker",
            daemon=True,
        )
        _worker_thread.start()


def _upload_worker() -> None:
    while True:
        video_id = _upload_queue.get()
        try:
            if video_id is None:
                return
            _perform_upload(video_id)
        except Exception as error:
            logger.error("YouTube upload worker error for video %s: %s", video_id, error, exc_info=True)
        finally:
            _upload_queue.task_done()


def enqueue_upload(video_id: int) -> bool:
    """Queue a completed video for upload. Returns False if already queued/done."""
    with get_db() as conn:
        cursor = conn.cursor()
        row = cursor.execute(
            "SELECT status, youtube_upload_status FROM processed_videos WHERE id = ?",
            (video_id,),
        ).fetchone()
        if not row:
            raise YouTubeUploadError("Video not found")
        if row[0] != "completed":
            raise YouTubeUploadError("Only completed timelapse videos can be uploaded")
        if row[1] in ("pending", "uploading", "completed"):
            return False
        cursor.execute(
            "UPDATE processed_videos SET youtube_upload_status = 'pending', "
            "youtube_upload_error = NULL WHERE id = ?",
            (video_id,),
        )
    _ensure_worker()
    _upload_queue.put(video_id)
    logger.info("Queued video %s for YouTube upload", video_id)
    return True


def resume_pending_uploads() -> None:
    """Recover queued uploads after a restart; mark interrupted transfers failed."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE processed_videos SET youtube_upload_status = 'failed', "
            "youtube_upload_error = 'Upload interrupted by application restart' "
            "WHERE youtube_upload_status = 'uploading'"
        )
        pending_ids = [
            row[0] for row in cursor.execute(
                "SELECT id FROM processed_videos WHERE youtube_upload_status = 'pending'"
            ).fetchall()
        ]
    for video_id in pending_ids:
        _ensure_worker()
        _upload_queue.put(video_id)
    if pending_ids:
        logger.info("Resumed %s pending YouTube upload(s)", len(pending_ids))
