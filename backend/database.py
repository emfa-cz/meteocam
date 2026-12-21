"""
Database models and initialization
"""
import sqlite3
from typing import Dict, Any
from contextlib import contextmanager
import secrets
import string
import logging
from . import config
from .utils import get_now, to_iso

logger = logging.getLogger(__name__)

@contextmanager
def get_db():
    """Context manager for database connections"""
    conn = sqlite3.connect(
        config.DATABASE_PATH,
        timeout=config.DATABASE_BUSY_TIMEOUT,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def generate_api_key(length: int = 32) -> str:
    """Generate a random alphanumeric API key"""
    alphabet = string.ascii_letters + string.digits
    return ''.join(secrets.choice(alphabet) for _ in range(length))


def ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> bool:
    """Idempotently add a column to an existing table.

    CREATE TABLE IF NOT EXISTS silently skips tables that already exist, so
    new columns added to the schema below are invisible to databases created
    by an older version. This helper performs the missing ALTER TABLE.

    Returns True if the column was added, False if it already existed.
    """
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column in existing:
        return False
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    logger.info(f"Migrated '{table}': added column '{column}'")
    return True


def _backfill_job_slugs(conn: sqlite3.Connection) -> None:
    """Assign a URL slug to any job that doesn't have one yet.

    Runs on every startup: existing jobs created before the slug column
    existed get one here, and a job whose slug was cleared (or whose name
    was left unset by an early return) is repaired rather than skipped.
    """
    from .helpers.slug_helpers import make_job_slug

    rows = conn.execute(
        "SELECT id, name FROM jobs WHERE slug IS NULL OR slug = ''"
    ).fetchall()
    for row in rows:
        slug = make_job_slug(conn.cursor(), row["name"], row["id"])
        conn.execute("UPDATE jobs SET slug = ? WHERE id = ?", (slug, row["id"]))
    if rows:
        logger.info(f"Assigned slugs to {len(rows)} job(s)")


def init_db():
    """Initialize the database with required tables"""
    with get_db() as conn:
        cursor = conn.cursor()
        
        # Settings table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        # Login sessions. Only the SHA-256 hash of each token is stored, so a
        # copied database cannot be replayed as a live session. Timestamps are
        # Unix epoch seconds to keep expiry comparisons timezone-proof.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                user_agent TEXT
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at)
        """)
        # Sessions belong to a user account (legacy rows have NULL = admin)
        ensure_column(conn, "sessions", "user_id", "INTEGER")

        # User accounts: 'admin' can do everything, 'viewer' is read-only
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'viewer',
                created_at TEXT NOT NULL
            )
        """)

        # Per-user camera wall preferences (layout, display options, selected
        # cameras). Keyed by an owner string such as 'user:1' so the row can be
        # shared by every browser signed in to that account; the JSON payload
        # is validated by the API models before it is written.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_wall_preferences (
                owner TEXT PRIMARY KEY,
                data TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        
        # Jobs table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                stream_type TEXT NOT NULL,
                start_datetime TEXT NOT NULL,
                end_datetime TEXT,
                interval_seconds INTEGER NOT NULL,
                framerate INTEGER NOT NULL,
                status TEXT DEFAULT 'active',
                capture_path TEXT NOT NULL,
                naming_pattern TEXT NOT NULL,
                capture_count INTEGER DEFAULT 0,
                storage_size INTEGER DEFAULT 0,
                warning_message TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                time_window_enabled INTEGER DEFAULT 0,
                time_window_start TEXT,
                time_window_end TEXT,
                next_scheduled_capture_at TEXT,
                last_captured_at TEXT,
                warning_threshold INTEGER DEFAULT 3,
                auto_build_enabled INTEGER DEFAULT 0,
                auto_build_interval_hours INTEGER DEFAULT 168,
                auto_build_time TEXT,
                auto_build_fps INTEGER DEFAULT 30,
                auto_build_quality TEXT DEFAULT 'medium',
                auto_build_resolution TEXT DEFAULT '1920x1080',
                last_auto_build_at TEXT,
                auto_build_in_progress INTEGER DEFAULT 0,
                auto_build_text_overlay TEXT,
                capture_quality TEXT DEFAULT 'maximum',
                capture_resolution TEXT DEFAULT 'native',
                retention_days INTEGER DEFAULT 0,
                source_width INTEGER,
                source_height INTEGER,
                dashboard_enabled INTEGER DEFAULT 0,
                dashboard_order INTEGER DEFAULT 0,
                snapshot_public INTEGER DEFAULT 0,
                slug TEXT,
                source_mode TEXT DEFAULT 'auto',
                detected_source_mode TEXT,
                image_etag TEXT,
                image_last_modified TEXT,
                image_hash TEXT
            )
        """)
        
        # Migrate databases created by older versions (CREATE TABLE IF NOT EXISTS
        # is a no-op for existing tables)
        ensure_column(conn, "jobs", "auto_build_time", "TEXT")
        ensure_column(conn, "jobs", "retention_days", "INTEGER DEFAULT 0")
        ensure_column(conn, "jobs", "dashboard_enabled", "INTEGER DEFAULT 0")
        ensure_column(conn, "jobs", "dashboard_order", "INTEGER DEFAULT 0")
        ensure_column(conn, "jobs", "snapshot_public", "INTEGER DEFAULT 0")
        ensure_column(conn, "jobs", "slug", "TEXT")
        # Weather / daylight capture + alerting / build extras
        ensure_column(conn, "jobs", "latitude", "REAL")
        ensure_column(conn, "jobs", "longitude", "REAL")
        ensure_column(conn, "jobs", "daylight_only", "INTEGER DEFAULT 0")
        ensure_column(conn, "jobs", "stale_alert_minutes", "INTEGER DEFAULT 0")
        ensure_column(conn, "jobs", "auto_build_encoder", "TEXT DEFAULT 'auto'")
        ensure_column(conn, "jobs", "auto_build_target_seconds", "INTEGER DEFAULT 0")
        # Per-job storage quota in MB (0 = unlimited)
        ensure_column(conn, "jobs", "storage_quota_mb", "INTEGER DEFAULT 0")
        # Static-image sources: capture only when the remote image changes.
        # `source_mode` is the user's choice (auto|stream|image);
        # `detected_source_mode` is the one-time auto-detection result, and the
        # remaining columns cache the HTTP validators + content hash of the
        # last stored snapshot so a restart doesn't re-save an unchanged image.
        ensure_column(conn, "jobs", "source_mode", "TEXT DEFAULT 'auto'")
        ensure_column(conn, "jobs", "detected_source_mode", "TEXT")
        ensure_column(conn, "jobs", "image_etag", "TEXT")
        ensure_column(conn, "jobs", "image_last_modified", "TEXT")
        ensure_column(conn, "jobs", "image_hash", "TEXT")
        # Optional YouTube auto-upload per job (global OAuth credentials live in
        # the settings table; see services/youtube_upload.py).
        ensure_column(conn, "jobs", "youtube_upload_enabled", "INTEGER DEFAULT 0")
        ensure_column(conn, "jobs", "youtube_title_template", "TEXT")
        ensure_column(conn, "jobs", "youtube_description_template", "TEXT")
        ensure_column(conn, "jobs", "youtube_tags", "TEXT DEFAULT ''")
        ensure_column(conn, "jobs", "youtube_category_id", "TEXT DEFAULT '22'")
        ensure_column(conn, "jobs", "youtube_privacy_status", "TEXT DEFAULT 'unlisted'")
        ensure_column(conn, "jobs", "youtube_playlist_id", "TEXT DEFAULT ''")
        ensure_column(conn, "jobs", "youtube_made_for_kids", "INTEGER DEFAULT 0")
        ensure_column(conn, "jobs", "youtube_upload_thumbnail", "INTEGER DEFAULT 1")
        
        # Every job needs a slug to publish its latest snapshot at /<slug>.
        # Backfill lazily instead of maintaining a NOT NULL constraint, so
        # this stays compatible with rows written by other code paths.
        _backfill_job_slugs(conn)
        
        # Captures table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS captures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER NOT NULL,
                file_path TEXT NOT NULL,
                file_size INTEGER NOT NULL,
                captured_at TEXT NOT NULL,
                is_favorite BOOLEAN DEFAULT 0,
                FOREIGN KEY (job_id) REFERENCES jobs (id) ON DELETE CASCADE
            )
        """)
        
        # Processed videos table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS processed_videos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER,
                job_name TEXT,
                name TEXT NOT NULL,
                file_path TEXT NOT NULL,
                file_size INTEGER NOT NULL,
                resolution TEXT NOT NULL,
                framerate INTEGER NOT NULL,
                quality TEXT NOT NULL,
                start_capture_id INTEGER,
                end_capture_id INTEGER,
                start_time TEXT,
                end_time TEXT,
                total_frames INTEGER NOT NULL,
                duration_seconds REAL NOT NULL,
                status TEXT DEFAULT 'processing',
                progress REAL DEFAULT 0,
                created_at TEXT NOT NULL,
                completed_at TEXT,
                thumbnail_path TEXT,
                build_source TEXT DEFAULT 'manual',
                file_hash TEXT,
                error_message TEXT,
                is_favorite BOOLEAN DEFAULT 0,
                text_overlay TEXT,
                FOREIGN KEY (job_id) REFERENCES jobs (id) ON DELETE SET NULL
            )
        """)

        # Columns added after these tables shipped; ensure_column upgrades an
        # existing database and is a cheap no-op where the column is present.
        # Capture-time weather snapshot (JSON of the overlay variables)
        ensure_column(conn, "captures", "weather", "TEXT")
        # Capture-time Sunsethue forecast snapshot (JSON, per event)
        ensure_column(conn, "captures", "sunsethue", "TEXT")
        # Encoder actually used for a build (display/debugging)
        ensure_column(conn, "processed_videos", "encoder", "TEXT")
        # YouTube upload state per built video: status is pending|uploading|
        # completed|failed; the remaining columns record the result for display
        # and for retrying a failed upload.
        ensure_column(conn, "processed_videos", "youtube_upload_status", "TEXT")
        ensure_column(conn, "processed_videos", "youtube_video_id", "TEXT")
        ensure_column(conn, "processed_videos", "youtube_upload_error", "TEXT")
        ensure_column(conn, "processed_videos", "youtube_uploaded_at", "TEXT")
        # Per-video YouTube metadata overrides, editable from the video detail
        # page. NULL means "not set" — the job's auto-upload config (or the
        # global defaults) is used instead. See services/youtube_upload.py.
        ensure_column(conn, "processed_videos", "youtube_title", "TEXT")
        ensure_column(conn, "processed_videos", "youtube_description", "TEXT")
        ensure_column(conn, "processed_videos", "youtube_privacy_status", "TEXT")
        ensure_column(conn, "processed_videos", "youtube_category_id", "TEXT")
        ensure_column(conn, "processed_videos", "youtube_tags", "TEXT")
        ensure_column(conn, "processed_videos", "youtube_playlist_id", "TEXT")
        ensure_column(conn, "processed_videos", "youtube_made_for_kids", "INTEGER")
        ensure_column(conn, "processed_videos", "youtube_upload_thumbnail", "INTEGER")
        
        # Create indexes
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_captures_job_id ON captures(job_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_captures_captured_at ON captures(captured_at)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_captures_job_time ON captures(job_id, captured_at)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_captures_favorite ON captures(job_id, is_favorite)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_videos_job_id ON processed_videos(job_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_videos_status ON processed_videos(status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_videos_job_status ON processed_videos(job_id, status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_jobs_dashboard ON jobs(dashboard_enabled, dashboard_order)")
        # Partial unique index: every job's slug must be unique, but jobs that
        # haven't been assigned one yet (NULL) must not collide with each other
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_slug ON jobs(slug) WHERE slug IS NOT NULL AND slug != ''"
        )
        
        # Tags tables
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                color TEXT NOT NULL DEFAULT '#6366f1',
                created_at TEXT NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS job_tags (
                job_id INTEGER NOT NULL,
                tag_id INTEGER NOT NULL,
                PRIMARY KEY (job_id, tag_id),
                FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE,
                FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS video_tags (
                video_id INTEGER NOT NULL,
                tag_id INTEGER NOT NULL,
                PRIMARY KEY (video_id, tag_id),
                FOREIGN KEY (video_id) REFERENCES processed_videos(id) ON DELETE CASCADE,
                FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE
            )
        """)
        
        # Seed default tags on fresh database
        default_tags = [
            ('Daily',        '#6366f1'),  # indigo
            ('Weekly',       '#8b5cf6'),  # violet
            ('Seasonal',     '#10b981'),  # emerald
            ('Construction', '#f59e0b'),  # amber
            ('Project',      '#3b82f6'),  # blue
            ('Nature',       '#22c55e'),  # green
            ('Weather',      '#06b6d4'),  # cyan
            ('Security',     '#ef4444'),  # red
            ('Event',        '#ec4899'),  # pink
            ('Archival',     '#78716c'),  # stone
        ]
        now = to_iso(get_now())
        cursor.executemany(
            "INSERT OR IGNORE INTO tags (name, color, created_at) VALUES (?, ?, ?)",
            [(name, color, now) for name, color in default_tags]
        )

        # Initialize API key if not exists
        cursor.execute("SELECT value FROM settings WHERE key = 'api_key'")
        if not cursor.fetchone():
            api_key = generate_api_key()
            now = to_iso(get_now())
            cursor.execute(
                "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                ('api_key', api_key, now)
            )

        # Drop legacy shared_links table (share feature removed)
        cursor.execute("DROP TABLE IF EXISTS shared_links")

        conn.commit()


def dict_from_row(row: sqlite3.Row) -> Dict[str, Any]:
    """Convert a sqlite3.Row to a dictionary"""
    return dict(zip(row.keys(), row))
