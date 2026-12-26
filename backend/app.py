"""
Main FastAPI application for Meteocam
"""
from fastapi import FastAPI, Depends, Request
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response
from contextlib import asynccontextmanager
from typing import Optional
import uvicorn
import logging
import threading
import sys
import os

from .database import init_db
from .routers import jobs, captures, videos, settings, storage, tags, devices, wall
from .services.capture_scheduler import CaptureScheduler
from .auth import verify_api_key, api_key_header, api_key_query, ensure_admin_user
from . import config


def get_app_version() -> str:
    """Read version from APP_VERSION env var, or VERSION file, or fallback."""
    env_ver = os.getenv("APP_VERSION", "").strip()
    if env_ver:
        return env_ver
    # Try reading VERSION file from project root
    for path in ["VERSION", "/app/VERSION"]:
        try:
            with open(path) as f:
                return f.read().strip()
        except FileNotFoundError:
            continue
    return "0.0.0"

# Configure logging
logging.basicConfig(
    level=getattr(logging, config.LOG_LEVEL, logging.INFO),
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)

logger = logging.getLogger(__name__)


class AccessLogFilter(logging.Filter):
    """Filter to suppress routine GET requests from access logs at INFO level"""
    def filter(self, record: logging.LogRecord) -> bool:
        # At INFO level, suppress routine GET requests
        if record.levelno == logging.INFO:
            message = record.getMessage()
            # Suppress GET requests to API endpoints for data loading
            if '"GET /api/' in message and any(endpoint in message for endpoint in [
                '/api/jobs',
                '/api/videos',
                '/api/captures',
                '/api/storage',

            ]):
                return False
            # Suppress static file requests, root path, health checks, and PWA assets
            if '"GET /static/' in message or '"GET / HTTP' in message or '"GET /health' in message:
                return False
            if '"GET /sw.js' in message or '"GET /manifest.json' in message:
                return False
        return True


# Apply filter to uvicorn access logger
uvicorn_access_logger = logging.getLogger("uvicorn.access")
uvicorn_access_logger.addFilter(AccessLogFilter())

# Global scheduler instance
scheduler = None


def _run_thumbnail_backfill():
    """Generate missing video thumbnails without blocking app startup."""
    from .services.video_processor import backfill_thumbnails
    try:
        backfill_thumbnails()
    except Exception as e:
        logger.error(f"Thumbnail backfill failed: {e}", exc_info=True)


def _run_video_path_repair():
    """Repair DB file paths left stale by previous partial rename attempts."""
    from .services.video_path_repair import repair_all_video_paths
    try:
        repair_all_video_paths()
    except Exception as e:
        logger.error(f"Video path repair failed: {e}", exc_info=True)


def _run_startup_video_maintenance():
    """Repair stale paths/disk names first, then backfill missing thumbnails.

    All steps can be slow on network/disk mounts and must never delay startup;
    running them in order in one worker avoids concurrent DB writes and lets
    thumbnail backfill use the repaired paths.
    """
    _run_video_path_repair()
    from .services.video_rename_service import reconcile_all_video_disk_names
    try:
        reconcile_all_video_disk_names()
    except Exception as e:
        logger.error(f"Video disk-name reconcile failed: {e}", exc_info=True)
    _run_thumbnail_backfill()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown events"""
    global scheduler
    
    # Startup
    init_db()

    # Ensure the web UI has an admin account before any request can be served
    ensure_admin_user()
    
    # Ensure required directories exist (use DB settings with config fallbacks)
    import os
    from .services.import_service import get_import_path
    for path_name, path_val in [("import", get_import_path()), ("staging", config.IMPORT_STAGING_DIR)]:
        try:
            os.makedirs(path_val, exist_ok=True)
        except PermissionError:
            logger.warning(f"Cannot create {path_name} directory: {path_val} (permission denied, skipping)")
    
    # Clean stale import staging directories (>2h old)
    from .services.import_service import cleanup_stale_staging
    cleanup_stale_staging()
    
    # Repair rows/paths broken by earlier partial rename attempts, sync on-disk
    # folder/file names with display names left app-only by metadata-only
    # versions, then backfill missing thumbnails — all in one background worker
    # so startup is never delayed and network filesystem scans cannot block the
    # event loop.
    threading.Thread(
        target=_run_startup_video_maintenance,
        name="video-maintenance",
        daemon=True,
    ).start()

    # Resume YouTube uploads that were queued before a restart
    from .services.youtube_upload import resume_pending_uploads
    resume_pending_uploads()
    
    scheduler = CaptureScheduler()
    scheduler.start()
    logger.info("Database initialized")
    logger.info(f"Capture scheduler started (Log Level: {config.LOG_LEVEL})")
    
    yield
    
    # Shutdown
    if scheduler:
        scheduler.stop()
        logger.info("Capture scheduler stopped")


app = FastAPI(
    title="Meteocam",
    description="Configuration and management tool for timelapse videos",
    version=get_app_version(),
    lifespan=lifespan,
    redirect_slashes=False,
    redoc_url=None  # Disable ReDoc, use Swagger UI only
)

# CORS middleware - same-origin only (web UI uses session cookies, external clients use API keys)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"

        # Static assets: revalidate on every load instead of trusting a blind
        # max-age. StaticFiles sends ETag/Last-Modified, so an unchanged file
        # is a cheap 304 — while a changed one is picked up immediately. A
        # stale cached app.js after an update used to break the UI for up to
        # a day (e.g. old JS querying elements the new HTML no longer has).
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"

        return response


app.add_middleware(SecurityHeadersMiddleware)

# Authentication endpoints (login/logout/password). No global API-key
# dependency: /status and /login must work while signed out.
from .routers import auth_router
app.include_router(auth_router.router, prefix="/api/auth", tags=["auth"])

# Weather lookups for job locations (current conditions, city search)
from .routers import weather
app.include_router(weather.router, prefix="/api/weather", tags=["weather"], dependencies=[Depends(verify_api_key)])

# Import router (separate for upload size limit)
from .routers import import_router
app.include_router(
    import_router.router,
    prefix="/api/import",
    tags=["import"],
    dependencies=[Depends(verify_api_key)]
)

# Include routers
app.include_router(jobs.router, prefix="/api/jobs", tags=["jobs"], dependencies=[Depends(verify_api_key)])
app.include_router(captures.router, prefix="/api/captures", tags=["captures"], dependencies=[Depends(verify_api_key)])
app.include_router(videos.router, prefix="/api/videos", tags=["videos"], dependencies=[Depends(verify_api_key)])
app.include_router(settings.router, prefix="/api/settings", tags=["settings"], dependencies=[Depends(verify_api_key)])
app.include_router(storage.router, prefix="/api/storage", tags=["storage"], dependencies=[Depends(verify_api_key)])
app.include_router(tags.router, prefix="/api/tags", tags=["tags"], dependencies=[Depends(verify_api_key)])
app.include_router(devices.router, prefix="/api/devices", tags=["devices"], dependencies=[Depends(verify_api_key)])
app.include_router(wall.router, prefix="/api/wall", tags=["wall"])
from .routers import event_router
app.include_router(event_router.router, prefix="/api", tags=["events"], dependencies=[Depends(verify_api_key)])

# Serve static files for frontend
app.mount("/static", StaticFiles(directory="frontend/static"), name="static")


def read_index_html() -> str:
    """Read the SPA shell with the version cache-buster substituted in."""
    with open("frontend/index.html") as f:
        return f.read().replace("__APP_VERSION__", app.version)


def _index_response():
    """Serve the SPA shell (HTML)."""
    from fastapi.responses import HTMLResponse
    return HTMLResponse(read_index_html())


@app.get("/")
async def read_root():
    """Serve the main frontend page with version-based cache busting"""
    return _index_response()


@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {"status": "healthy", "scheduler": scheduler.is_running() if scheduler else False}


@app.get("/manifest.json")
async def manifest():
    """Serve PWA manifest"""
    from fastapi.responses import FileResponse
    return FileResponse("frontend/manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def service_worker():
    """Serve service worker from root scope"""
    from fastapi.responses import FileResponse
    return FileResponse("frontend/sw.js", media_type="application/javascript")


@app.get("/{slug}")
async def job_latest_snapshot(
    slug: str,
    request: Request,
    api_key_header: Optional[str] = Depends(api_key_header),
    api_key_query: Optional[str] = Depends(api_key_query),
):
    """
    Serve a job's latest snapshot as a plain JPEG at /<job-slug>.

    This is the embeddable "live camera" URL: point an <img> tag at it and it
    shows the most recent snapshot, updating on its own every time the job
    captures a new one — the path stays the same, only the bytes behind it
    change.

    Access is per job. By default the URL is protected exactly like the rest of
    the API (a signed-in browser session, or `?api_key=...` when embedding it
    from another host, since a plain <img> tag can't send a header). A job can
    opt out of that requirement with its "Public Snapshot URL" setting, which
    is what makes the URL usable as a bare embed on a site that isn't the
    Meteocam host.

    Registered above the SPA catch-all so it takes precedence. Any path that
    isn't a job slug falls through to the SPA shell, which keeps every
    existing client-side route (and any unknown one) working unchanged.

    Auth is applied by hand rather than via `dependencies=[...]` on purpose:
    a decorator-level dependency would run before the fallthrough below and
    turn every SPA route and unknown path into a 401, since the app shell is
    not an authenticated resource.
    """
    from fastapi import HTTPException
    from fastapi.responses import FileResponse
    from .database import get_db
    from .helpers.db_helpers import fetch_one
    from .helpers.file_helpers import resolve_capture_path, validate_path_within
    from .helpers.slug_helpers import RESERVED_SLUGS
    from .services.import_service import get_captures_path

    normalized = slug.lower()
    if normalized in RESERVED_SLUGS:
        return _index_response()

    with get_db() as conn:
        cursor = conn.cursor()
        job = fetch_one(
            cursor,
            "SELECT id, name, snapshot_public FROM jobs WHERE slug = ?",
            (normalized,),
        )
        if not job:
            # Not a job — hand back to the SPA rather than 404ing, so unknown
            # paths keep behaving exactly as they did before this route existed.
            return _index_response()

        capture = fetch_one(
            cursor,
            "SELECT file_path FROM captures WHERE job_id = ? ORDER BY captured_at DESC, id DESC LIMIT 1",
            (job["id"],),
        )

    if not job["snapshot_public"]:
        await verify_api_key(request, api_key_header, api_key_query)

    if not capture:
        raise HTTPException(
            status_code=404,
            detail=f"No snapshot captured yet for job '{job['name']}'",
        )

    file_path = resolve_capture_path(capture["file_path"])
    try:
        file_path = validate_path_within(file_path, get_captures_path())
    except ValueError:
        raise HTTPException(status_code=404, detail="Snapshot not found") from None

    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="Snapshot not found on disk")
    if not os.access(file_path, os.R_OK):
        raise HTTPException(status_code=403, detail="No read permission for snapshot file")

    # no-cache rather than a long max-age: this URL is only useful if it tracks
    # the newest snapshot, so a cached frame must never be reused blindly.
    return FileResponse(
        file_path,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-cache",
            # Lets the service worker recognise these frames as volatile and
            # leave them out of the cache entirely.
            "X-Meteocam-Live-Snapshot": normalized,
        },
    )


@app.get("/{path:path}")
async def frontend_catchall(path: str):
    """Catch-all route for frontend SPA paths (e.g., /jobs/42, /timelapses/5)."""
    return _index_response()


if __name__ == "__main__":
    uvicorn.run("app:app", host="0.0.0.0", port=8080, reload=True)
