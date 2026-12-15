"""
YouTube live-stream support.

A YouTube watch/live page is not a media URL that ffmpeg can open directly.
yt-dlp extracts the current playable manifest URL (HLS/DASH) from the page;
ffmpeg then grabs a single frame from that manifest, exactly like any other
HTTP source. The manifest URL is temporary, so it is resolved again for every
capture -- YouTube may also move the stream between CDN hosts at any time.

Anonymous resolution works for most public streams, but YouTube increasingly
answers datacenter IPs with "Sign in to confirm you're not a bot". yt-dlp can
only get past that with a signed-in session, so Meteocam accepts a
Netscape-format ``cookies.txt`` (uploaded in Settings, or mounted and pointed
at with ``YOUTUBE_COOKIES_FILE``). Each resolution hands yt-dlp a private copy
of that file: yt-dlp rewrites the cookie jar after a run and captures may
overlap, so sharing one file would let two runs corrupt it. When yt-dlp
refreshed the cookies, the copy is written back (unless the user uploaded a
new file in the meantime) so the session keeps rotating instead of freezing.

A signed-in session has a side effect on live streams: the cookie-capable
player clients no longer expose the HLS manifests ffmpeg needs and yt-dlp
fails with "No video formats found" even though the stream is live. So a
resolution that finds no formats is retried with a cookie-compatible client
that still returns manifests (``web_embedded``) and, as a last resort, without
cookies at all. Public streams need no session; only the bot check does.
"""
import hashlib
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .. import config
from ..helpers.url_helpers import is_youtube_url, scrub_credentials_from_text

logger = logging.getLogger(__name__)

# A browser export for a single site is a few kilobytes; anything this large
# is not a cookies.txt and should not be written to disk.
MAX_COOKIES_BYTES = 1024 * 1024

_COOKIE_DOMAINS = ("youtube.com", "google.com", "youtu.be")

# Cookie names Google/YouTube set on a signed-in browser session. They are not
# required to pass validation (other names may work), but their absence means
# the export was made while signed out and will not satisfy the bot check.
_LOGIN_COOKIE_NAMES = frozenset({
    "sid", "ssid", "hsid", "apisid", "sapisid", "login_info",
    "__secure-1psid", "__secure-3psid",
    "__secure-1papisid", "__secure-3papisid",
})

# Serializes writes of refreshed cookie jars (resolutions run on threads).
_cookies_write_lock = threading.Lock()


class YouTubeResolveError(RuntimeError):
    """Raised when yt-dlp cannot turn a YouTube page into a media URL."""


class YouTubeCookieError(ValueError):
    """Raised when an uploaded cookies.txt is missing or unusable."""


def _extract_error(stderr: bytes) -> str:
    """Turn yt-dlp's stderr into one short, user-facing line."""
    text = (stderr or b'').decode('utf-8', errors='replace').strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return "yt-dlp could not resolve the YouTube stream"
    # yt-dlp prefixes its real diagnostics with ERROR:; prefer the last one.
    for line in reversed(lines):
        if line.upper().startswith('ERROR:'):
            return line[6:].strip()[:200]
    return lines[-1][:200]


def _is_sign_in_error(message: str) -> bool:
    """Does this yt-dlp error mean YouTube demanded a signed-in session?"""
    text = message.lower().replace('\u2019', "'")
    return any(marker in text for marker in (
        "sign in to confirm",
        "use --cookies",
        "cookies are no longer valid",
        "login required",
        "accounts.google.com",
    ))


# Live streams are only exposed by some YouTube player clients. yt-dlp reports
# this as a format-selection failure rather than as a network error.
_NO_FORMATS_MARKERS = (
    "no video formats found",
    "no formats available",
    "requested format is not available",
)

# Attached cookies make yt-dlp's default clients drop live-stream manifests,
# while ``web_embedded`` accepts cookies and keeps returning HLS formats.
COOKIE_LIVE_EXTRACTOR_ARGS = "youtube:player_client=web_embedded"

_NO_FORMATS_HELP = (
    "YouTube returned no playable formats (the stream may have ended, or the "
    "signed-in cookies hide live formats). Try a fresh cookies.txt or remove "
    "the cookies in Settings -> YouTube Cookies."
)


def _is_no_formats_error(message: str) -> bool:
    """Did yt-dlp find the page but no usable video format?"""
    text = message.lower()
    return any(marker in text for marker in _NO_FORMATS_MARKERS)


# ---------------------------------------------------------------------------
# cookies.txt storage (Settings page / YOUTUBE_COOKIES_FILE)
# ---------------------------------------------------------------------------

def cookies_path() -> Path:
    """Where the Netscape cookies.txt lives. Read from config on every call so
    tests and a changed environment never resolve a stale path."""
    configured = (config.YOUTUBE_COOKIES_FILE or '').strip()
    if configured:
        return Path(configured)
    return config.DATA_DIR / "youtube-cookies.txt"


def cookies_file_available() -> bool:
    """True when a non-empty cookies file is configured on disk."""
    try:
        path = cookies_path()
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _parse_cookie_lines(text: str) -> list[tuple[str, str]]:
    """Return (domain, name) for every Netscape cookie line in ``text``.

    The format is tab-separated: domain, flag, path, secure, expiry, name,
    value. Comment lines start with ``#`` -- except ``#HttpOnly_``, which
    prefixes a real cookie line that many exporters emit.
    """
    cookies: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip().lstrip('\ufeff')
        if not line:
            continue
        if line.startswith('#'):
            if not line.startswith('#HttpOnly_'):
                continue
            line = line[len('#HttpOnly_'):]
        fields = line.split('\t')
        if len(fields) < 7:
            continue
        domain = fields[0].strip().lower()
        name = fields[5].strip().lower()
        if domain and name:
            cookies.append((domain, name))
    return cookies


def cookie_status() -> dict:
    """Describe the stored cookies without ever returning their contents."""
    path = cookies_path()
    status = {
        'configured': False,
        'cookie_count': 0,
        'youtube_cookie_count': 0,
        'login_cookie_count': 0,
        'updated_at': None,
        'path': str(path),
        'message': '',
    }
    try:
        if not path.is_file():
            return status
        text = path.read_text(encoding='utf-8', errors='replace')
        mtime = path.stat().st_mtime
    except OSError:
        return status

    cookies = _parse_cookie_lines(text)
    youtube_cookies = [
        name for domain, name in cookies
        if any(key in domain for key in _COOKIE_DOMAINS)
    ]
    status.update(
        configured=bool(youtube_cookies),
        cookie_count=len(cookies),
        youtube_cookie_count=len(youtube_cookies),
        login_cookie_count=sum(1 for name in youtube_cookies if name in _LOGIN_COOKIE_NAMES),
        updated_at=datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat(),
    )
    return status


def save_cookies(text: str) -> dict:
    """Validate and store an uploaded cookies.txt; returns its new status."""
    if not text or not text.strip():
        raise YouTubeCookieError("Paste the contents of a cookies.txt file")
    payload = text.encode('utf-8')
    if len(payload) > MAX_COOKIES_BYTES:
        raise YouTubeCookieError("Cookies file is too large (limit 1 MB)")

    cookies = _parse_cookie_lines(text)
    if not cookies:
        raise YouTubeCookieError(
            "This does not look like a Netscape cookies.txt file. Export YouTube "
            "cookies with a browser extension (for example \"Get cookies.txt "
            "LOCALLY\") and paste the whole file, including the # Netscape header."
        )
    youtube_cookies = [
        name for domain, name in cookies
        if any(key in domain for key in _COOKIE_DOMAINS)
    ]
    if not youtube_cookies:
        raise YouTubeCookieError(
            "The file contains no YouTube or Google cookies. Sign in to "
            "youtube.com in the browser you export from, then export cookies "
            "for that site."
        )

    path = cookies_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=str(path.parent), prefix='.youtube-cookies-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(payload)
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise

    login_cookies = sum(1 for name in youtube_cookies if name in _LOGIN_COOKIE_NAMES)
    logger.info("Stored YouTube cookies: %d total, %d YouTube/Google, %d login cookies",
                len(cookies), len(youtube_cookies), login_cookies)

    status = cookie_status()
    status['message'] = (
        "Cookies saved"
        if login_cookies else
        "Cookies saved, but no YouTube login cookies were found. Export them "
        "while signed in to youtube.com, otherwise the bot check will persist."
    )
    return status


def clear_cookies() -> bool:
    """Delete the stored cookies file. Returns True if one existed."""
    try:
        cookies_path().unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as e:
        logger.error("Could not remove YouTube cookies: %s", e)
        raise YouTubeCookieError(f"Could not remove the cookies file: {e}")


# ---------------------------------------------------------------------------
# yt-dlp resolution
# ---------------------------------------------------------------------------

def _file_digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _persist_refreshed_cookies(canonical: Path, refreshed: str,
                               original_digest: str | None) -> None:
    """Copy yt-dlp's updated cookie jar back over the stored file.

    Google rotates session cookies while yt-dlp runs; preserving them makes
    the login last far longer than a frozen export. The write is skipped when
    the stored file changed meanwhile (for example a fresh upload), so a user
    never loses newly pasted cookies to an in-flight capture.
    """
    if not original_digest:
        return
    with _cookies_write_lock:
        if _file_digest(canonical) != original_digest:
            return
        try:
            payload = Path(refreshed).read_bytes()
        except OSError:
            return
        if not payload or hashlib.sha256(payload).hexdigest() == original_digest:
            return
        refreshed_cookies = _parse_cookie_lines(payload.decode('utf-8', errors='replace'))
        if not any(any(key in domain for key in _COOKIE_DOMAINS)
                   for domain, _ in refreshed_cookies):
            return  # never replace valid cookies with an empty/garbled jar

        fd, tmp_path = tempfile.mkstemp(
            dir=str(canonical.parent), prefix='.youtube-cookies-', suffix='.tmp'
        )
        try:
            with os.fdopen(fd, 'wb') as handle:
                handle.write(payload)
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, canonical)
        except OSError as e:
            logger.warning("Could not store refreshed YouTube cookies: %s", e)
            try:
                os.remove(tmp_path)
            except OSError:
                pass


@contextmanager
def _cookie_file_argument():
    """Yield a private copy of the cookies file for one yt-dlp run, or None."""
    path = cookies_path()
    if config.YOUTUBE_COOKIES_FROM_BROWSER or not cookies_file_available():
        yield None
        return

    original_digest = _file_digest(path)
    fd, tmp_path = tempfile.mkstemp(prefix='yt-dlp-cookies-', suffix='.txt')
    try:
        os.close(fd)
        shutil.copyfile(path, tmp_path)
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        yield tmp_path
    finally:
        try:
            _persist_refreshed_cookies(path, tmp_path, original_digest)
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _build_command(url: str, cookie_file: str | None,
                   extractor_args: str = "", use_cookies: bool = True) -> list[str]:
    cmd = [
        sys.executable, '-m', 'yt_dlp',
        '--ignore-config',
        '--no-playlist',
        '--no-warnings',
        '--no-progress',
        '--skip-download',
    ]
    if use_cookies:
        if cookie_file:
            cmd.extend(['--cookies', cookie_file])
        elif config.YOUTUBE_COOKIES_FROM_BROWSER:
            cmd.extend(['--cookies-from-browser', config.YOUTUBE_COOKIES_FROM_BROWSER])
    if extractor_args:
        cmd.extend(['--extractor-args', extractor_args])
    # The ``bv*/b`` selector prefers a video-only format (best resolution) and
    # falls back to a combined stream; ``-g`` prints the resolved URL.
    cmd.extend(['-f', 'bv*[protocol^=m3u8]/b[protocol^=m3u8]/bv*/b', '-g', url])
    return cmd


def _resolution_attempts(cookie_file: str | None) -> list[dict]:
    """yt-dlp variants to try, most preferred first.

    The first attempt is exactly what the environment asks for. The fallbacks
    exist because a signed-in session changes which formats YouTube exposes:
    with cookies attached the default clients report no live-stream formats,
    so the same public stream that resolves anonymously fails with "No video
    formats found". ``web_embedded`` supports cookies and still returns HLS;
    dropping the cookies is the final safety net.
    """
    attempts = [{
        'label': 'default',
        'extractor_args': config.YOUTUBE_EXTRACTOR_ARGS,
        'use_cookies': True,
    }]
    if cookie_file or config.YOUTUBE_COOKIES_FROM_BROWSER:
        attempts.append({
            'label': 'web_embedded',
            'extractor_args': COOKIE_LIVE_EXTRACTOR_ARGS,
            'use_cookies': True,
        })
        attempts.append({
            'label': 'anonymous',
            'extractor_args': '',
            'use_cookies': False,
        })
    return attempts


def _sign_in_help() -> str:
    """A short, actionable message for YouTube's bot check."""
    if config.YOUTUBE_COOKIES_FROM_BROWSER:
        return ("YouTube requires a signed-in session and the browser cookies "
                "could not be used. Export a cookies.txt and upload it in "
                "Settings instead.")
    status = cookie_status()
    if status['login_cookie_count']:
        return ("YouTube rejected the stored cookies (they may have expired). "
                "Sign in to youtube.com again, export a fresh cookies.txt and "
                "upload it in Settings -> YouTube Cookies.")
    if status['configured']:
        return ("The stored cookies contain no YouTube login session. Export "
                "cookies while signed in to youtube.com and upload them in "
                "Settings -> YouTube Cookies.")
    return ("YouTube requires sign-in cookies from this server (bot check). "
            "Export a cookies.txt from a signed-in browser and upload it in "
            "Settings -> YouTube Cookies, or mount one and set "
            "YOUTUBE_COOKIES_FILE.")


def _run_yt_dlp(cmd: list[str]) -> subprocess.CompletedProcess:
    """Run one yt-dlp resolution; raises when the runner itself fails."""
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            timeout=config.YOUTUBE_RESOLVE_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise YouTubeResolveError("timed out resolving the YouTube stream")
    except FileNotFoundError:
        logger.error("yt-dlp is not available")
        raise YouTubeResolveError("yt-dlp is not installed in this container")


def _stream_urls(stdout: bytes | None) -> list[str]:
    return [
        line.strip() for line in
        (stdout or b'').decode('utf-8', errors='replace').splitlines()
        if line.strip().startswith(('http://', 'https://'))
    ]


def _resolve_with_fallback(url: str, cookie_file: str | None) -> str:
    """Try each attempt in turn; only format failures fall through.

    A stream that is offline, private or age-restricted fails on the first
    attempt with a different error and is reported immediately. Only the
    "found the page but no formats" case is worth retrying with another
    player client or without cookies.
    """
    last_message = "yt-dlp could not resolve the YouTube stream"
    for attempt in _resolution_attempts(cookie_file):
        cmd = _build_command(
            url,
            cookie_file,
            extractor_args=attempt['extractor_args'],
            use_cookies=attempt['use_cookies'],
        )
        try:
            result = _run_yt_dlp(cmd)
        except YouTubeResolveError as e:
            logger.error("YouTube stream resolution failed (%s): %s", attempt['label'], e)
            raise

        if result.returncode == 0:
            urls = _stream_urls(result.stdout)
            if urls:
                if attempt['label'] != 'default':
                    logger.info("YouTube stream resolved with the %s fallback: %s",
                                attempt['label'], url)
                return urls[0]
            last_message = "yt-dlp returned no playable stream URL"
            logger.warning("yt-dlp returned no URL (%s attempt): %s",
                           attempt['label'], url)
            continue

        message = _extract_error(result.stderr)
        if _is_sign_in_error(message):
            logger.warning("YouTube asked for a signed-in session: %s", url)
            raise YouTubeResolveError(_sign_in_help())
        if not _is_no_formats_error(message):
            logger.error("YouTube stream resolution failed (%s): %s",
                         attempt['label'], message)
            raise YouTubeResolveError(message)

        logger.warning("yt-dlp found no formats with the %s client: %s",
                       attempt['label'], url)
        last_message = message

    if _is_no_formats_error(last_message):
        last_message = _NO_FORMATS_HELP
    logger.error("YouTube stream resolution failed: %s", last_message)
    raise YouTubeResolveError(last_message)


def resolve_youtube_stream_url(url: str) -> str:
    """Return a direct, currently-playable media URL for a YouTube page."""
    if not is_youtube_url(url):
        raise YouTubeResolveError("Not a YouTube URL")

    try:
        with _cookie_file_argument() as cookie_file:
            return _resolve_with_fallback(url, cookie_file)
    except YouTubeResolveError:
        raise
    except Exception as e:
        msg = scrub_credentials_from_text(str(e), url)
        logger.error("YouTube stream resolution failed: %s", msg)
        raise YouTubeResolveError(msg[:200])
