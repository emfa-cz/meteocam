"""
Notification dispatcher — fans an event out to every enabled channel.

Channels:

* **Webhook** (``webhook.py``): JSON POST to a user-defined URL, Home
  Assistant-friendly payload template.
* **ntfy** (here): plain push notifications via any ntfy server
  (https://ntfy.sh by default, self-hosted instances work too).

Both channels share the same event filter (the ``webhook_events`` setting) —
keep that key name for backwards compatibility. Adding a channel means adding
a ``_spawn_*`` sender here; call sites only ever use :func:`send_event`.

Event catalogue (what users can be notified about):

* ``warning`` — a job hit its consecutive-failure threshold
* ``recovered`` — a previously failing job captured successfully again
* ``stale_capture`` — an active job produced no new snapshot for its
  configured stale-alert window (camera offline, stream hung, ...)
* ``completed`` — a job reached its scheduled end
* ``auto_build_complete`` / ``auto_build_failed`` — scheduled video builds
* ``video_build_completed`` / ``video_build_failed`` — manual builds
* ``retention_cleanup`` — expired snapshots were deleted
* ``youtube_upload_completed`` / ``youtube_upload_failed`` — auto-uploads
"""
import logging
import threading
import urllib.error
import urllib.request
from typing import Dict, Tuple

from ..database import get_db
from .webhook import build_event_message, send_webhook_event

logger = logging.getLogger(__name__)

NTFY_DEFAULTS = {
    'ntfy_enabled': 'false',
    'ntfy_server': 'https://ntfy.sh',
    'ntfy_topic': '',
    'ntfy_token': '',
}

# Events that deserve the user's attention right now get high priority in ntfy
_HIGH_PRIORITY_EVENTS = {
    'warning', 'stale_capture', 'storage_low', 'auto_build_failed', 'video_build_failed',
    'youtube_upload_failed',
}


def _get_ntfy_settings() -> Dict[str, str]:
    settings = dict(NTFY_DEFAULTS)
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT key, value FROM settings WHERE key IN (?, ?, ?, ?)",
                tuple(NTFY_DEFAULTS.keys())
            )
            for row in cursor.fetchall():
                settings[row[0]] = row[1]
    except Exception as e:
        logger.error(f"Failed to load ntfy settings: {e}")
    return settings


def _event_allowed(event: str) -> bool:
    """Shared event filter; empty means all events."""
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = 'webhook_events'"
            ).fetchone()
        allowed = (row[0] if row else '') or ''
    except Exception:
        allowed = ''
    if not allowed:
        return True
    return event in [e.strip() for e in allowed.split(',') if e.strip()]


def send_event(event: str, job_name: str, job_id: int,
               failure_count: int = 0, error_message: str = '',
               detail: str = '') -> None:
    """Deliver one event to every enabled channel (fire-and-forget)."""
    send_webhook_event(event, job_name, job_id, failure_count, error_message)
    _spawn_ntfy(event, job_name, failure_count, error_message, detail)


def _spawn_ntfy(event: str, job_name: str, failure_count: int,
                error_message: str, detail: str) -> None:
    threading.Thread(
        target=_send_ntfy_sync,
        args=(event, job_name, failure_count, error_message, detail),
        daemon=True,
    ).start()


def _ntfy_request(server: str, topic: str, token: str, body: str,
                  title: str, priority: str) -> Tuple[bool, str]:
    """POST one notification to an ntfy server. Returns (success, message)."""
    url = f"{server.rstrip('/')}/{topic.strip('/')}"
    headers = {"Content-Type": "text/plain"}
    # HTTP headers must stay latin-1-safe; fall back to a plain body otherwise
    if title.isascii():
        headers["Title"] = title
    else:
        body = f"{title}\n\n{body}"
    if priority:
        headers["Priority"] = priority
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        req = urllib.request.Request(url, data=body.encode('utf-8'),
                                     headers=headers, method='POST')
        with urllib.request.urlopen(req, timeout=10) as resp:
            return True, f"HTTP {resp.status}"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code} - {e.reason}"
    except Exception as e:
        return False, str(e)


def _send_ntfy_sync(event: str, job_name: str, failure_count: int,
                    error_message: str, detail: str) -> None:
    settings = _get_ntfy_settings()
    if settings['ntfy_enabled'] != 'true' or not settings['ntfy_topic']:
        return
    if not _event_allowed(event):
        return

    title, message = build_event_message(event, job_name, failure_count, error_message, detail)
    priority = "high" if event in _HIGH_PRIORITY_EVENTS else "default"
    ok, result = _ntfy_request(
        settings['ntfy_server'] or NTFY_DEFAULTS['ntfy_server'],
        settings['ntfy_topic'],
        settings['ntfy_token'],
        message,
        title,
        priority,
    )
    if ok:
        logger.info(f"ntfy [{event}] sent for job {job_name}: {result}")
    else:
        logger.error(f"ntfy [{event}] failed for job {job_name}: {result}")


def send_test_ntfy(server: str, topic: str, token: str) -> Tuple[bool, str]:
    """Send a test notification; used by the settings page button."""
    if not topic.strip():
        return False, "Topic is required"
    ok, result = _ntfy_request(
        server or NTFY_DEFAULTS['ntfy_server'],
        topic,
        token,
        "This is a test notification from Meteocam.",
        "Test: Meteocam",
        "default",
    )
    return ok, ("Notification sent successfully" if ok else f"Failed: {result}")
