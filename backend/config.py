"""
Configuration management for the application
"""
import os
from pathlib import Path

# Base paths
BASE_DIR = Path(__file__).resolve().parent.parent  # /app
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

# Database
DATABASE_PATH = str(DATA_DIR / "meteocam.db")

# Default paths (hardcoded, customizable per job/video)
DEFAULT_CAPTURES_PATH = "/captures"
DEFAULT_VIDEOS_PATH = "/timelapses"
DEFAULT_IMPORT_PATH = "/imports"

# Import settings
IMPORT_STAGING_DIR = str(BASE_DIR / "import-staging")
MAX_UPLOAD_SIZE = 25 * 1024 * 1024 * 1024  # 25GB

# Default naming patterns
DEFAULT_CAPTURE_PATTERN = "{job_name}_{count}_{timestamp}"

# Server settings
HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", 8080))

# Logging settings
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

# FFMPEG settings
FFMPEG_TIMEOUT = int(os.getenv("FFMPEG_TIMEOUT", 30))

# How many captures may run at once. Each job can still have only one capture
# in flight; the pool size bounds how many different jobs can capture in
# parallel. It should be at least the number of cameras so a slow source never
# starves the others.
CAPTURE_MAX_WORKERS = int(os.getenv("CAPTURE_MAX_WORKERS", 8))

# SQLite write-lock wait. Concurrent captures, auto-builds and the retention
# sweep all write to the same database; a short default (5 s) made captures
# fail with "database is locked" while a build or cleanup held the lock.
DATABASE_BUSY_TIMEOUT = float(os.getenv("DATABASE_BUSY_TIMEOUT", 30))

# YouTube live streams are resolved to a temporary direct media URL with
# yt-dlp before ffmpeg grabs a frame. Extraction does its own network round
# trips, so it gets a more generous timeout than a plain HTTP snapshot.
YOUTUBE_RESOLVE_TIMEOUT = int(os.getenv("YOUTUBE_RESOLVE_TIMEOUT", 60))

# YouTube answers anonymous requests from server IPs with "Sign in to confirm
# you're not a bot". Meteocam hands yt-dlp a Netscape-format cookies.txt
# exported from a signed-in browser; by default it lives with the rest of the
# persistent data. The Settings page (YouTube Cookies) writes the same file.
YOUTUBE_COOKIES_FILE = os.getenv(
    "YOUTUBE_COOKIES_FILE", str(DATA_DIR / "youtube-cookies.txt")
).strip()

# Alternative for installations that run the app outside a container: read
# cookies straight from a local browser profile, e.g. "firefox" or
# "chrome:Default". Takes precedence over YOUTUBE_COOKIES_FILE when set.
YOUTUBE_COOKIES_FROM_BROWSER = os.getenv("YOUTUBE_COOKIES_FROM_BROWSER", "").strip()

# Extra yt-dlp extractor arguments, e.g.
# "youtube:player_client=default,mweb". Useful when a specific YouTube client
# works better from the host's IP; empty by default.
YOUTUBE_EXTRACTOR_ARGS = os.getenv("YOUTUBE_EXTRACTOR_ARGS", "").strip()

# Video build watchdog: if a video-build ffmpeg process produces no stderr
# output at all for this many seconds, it's considered hung (e.g. deadlocked
# on a corrupted frame) and is killed so it can't block a background-task
# worker thread forever. This is an idle/staleness timeout, not a total
# build-duration timeout -- a legitimately long build that's still steadily
# producing progress output is never affected by it.
VIDEO_BUILD_STALL_TIMEOUT = int(os.getenv("VIDEO_BUILD_STALL_TIMEOUT", 120))

# Version check settings
# Controls the outbound call to the GitHub releases API made when the Settings
# page loads. Set VERSION_CHECK=false to disable it entirely (no network call).
VERSION_CHECK_ENABLED = os.getenv("VERSION_CHECK", "true").strip().lower() not in ("false", "0", "no", "off")

# Authentication
# ADMIN_PASSWORD pins the web-interface password on every start. When it is
# empty, an initial password is generated once and printed to the container log.
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "").strip()

# How long a browser login stays valid before requiring the password again.
SESSION_MAX_AGE_DAYS = int(os.getenv("SESSION_MAX_AGE_DAYS", "30"))

# Timezone Configuration
# The TZ environment variable determines the timezone for all datetime operations
# This includes:
# - Job scheduling and capture timing
# - Timestamp generation for filenames
# - Database timestamp storage (stored as ISO with timezone info)
# - API responses
# Set via docker-compose.yml environment variable, e.g., TZ=America/Chicago
# Default: UTC
TIMEZONE = os.getenv("TZ", "UTC")
