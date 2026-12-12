"""
YouTube live-stream support.

A YouTube watch/live page is not a media URL that ffmpeg can open directly.
yt-dlp extracts the current playable manifest URL (HLS/DASH) from the page;
ffmpeg then grabs a single frame from that manifest, exactly like any other
HTTP source. The manifest URL is temporary, so it is resolved again for every
capture -- YouTube may also move the stream between CDN hosts at any time.
"""
import logging
import subprocess
import sys

from .. import config
from ..helpers.url_helpers import is_youtube_url, scrub_credentials_from_text

logger = logging.getLogger(__name__)


class YouTubeResolveError(RuntimeError):
    """Raised when yt-dlp cannot turn a YouTube page into a media URL."""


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


def resolve_youtube_stream_url(url: str) -> str:
    """Return a direct, currently-playable media URL for a YouTube page.

    Uses the bundled yt-dlp module. The ``bv*/b`` selector prefers a
    video-only format (best resolution) and falls back to a combined stream;
    ``-g`` prints the resolved URL instead of downloading anything.
    """
    if not is_youtube_url(url):
        raise YouTubeResolveError("Not a YouTube URL")

    cmd = [
        sys.executable, '-m', 'yt_dlp',
        '--ignore-config',
        '--no-playlist',
        '--no-warnings',
        '--no-progress',
        '--skip-download',
        '-f', 'bv*[protocol^=m3u8]/b[protocol^=m3u8]/bv*/b',
        '-g', url,
    ]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            timeout=config.YOUTUBE_RESOLVE_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        logger.error("YouTube stream resolution timed out: %s", url)
        raise YouTubeResolveError("timed out resolving the YouTube stream")
    except FileNotFoundError:
        logger.error("yt-dlp is not available")
        raise YouTubeResolveError("yt-dlp is not installed in this container")
    except Exception as e:
        msg = scrub_credentials_from_text(str(e), url)
        logger.error("YouTube stream resolution failed: %s", msg)
        raise YouTubeResolveError(msg[:200])

    if result.returncode != 0:
        message = _extract_error(result.stderr)
        logger.error("YouTube stream resolution failed: %s", message)
        raise YouTubeResolveError(message)

    lines = [
        line.strip() for line in
        (result.stdout or b'').decode('utf-8', errors='replace').splitlines()
        if line.strip().startswith(('http://', 'https://'))
    ]
    if not lines:
        raise YouTubeResolveError("yt-dlp returned no playable stream URL")
    return lines[0]
