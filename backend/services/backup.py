"""
Backup and restore of the application state.

A backup is a ZIP containing a consistent snapshot of the SQLite database
(taken with sqlite3's backup API, safe while the app is running), the uploaded
watermark images, and a manifest with the app version. Capture images and
built videos are NOT included — they live in their own volumes and can be
exported per job from the UI.

Restore replaces the live database (keeping a timestamped copy of the previous
one), extracts the watermarks, and re-runs the schema migration. The app
should be restarted afterwards so every background thread starts with the
restored data.
"""
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Tuple

from .. import config

logger = logging.getLogger(__name__)

DB_MEMBER = "meteocam.db"
MANIFEST_MEMBER = "MANIFEST.json"
WATERMARK_PREFIX = "watermarks/"


def _app_version() -> str:
    env = os.getenv("APP_VERSION", "").strip()
    if env:
        return env
    try:
        return (Path(config.BASE_DIR) / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "0.0.0"


def build_backup_zip() -> Tuple[str, str]:
    """Create a backup ZIP in a fresh temp directory.

    Returns (zip_path, temp_dir) — the caller serves the file and cleans the
    temp directory afterwards."""
    from ..utils import get_now, to_iso

    tmp_dir = tempfile.mkdtemp(prefix="meteocam_backup_")
    db_copy = os.path.join(tmp_dir, DB_MEMBER)

    source = sqlite3.connect(config.DATABASE_PATH)
    destination = sqlite3.connect(db_copy)
    try:
        source.backup(destination)
    finally:
        destination.close()
        source.close()

    zip_path = os.path.join(
        tmp_dir, f"meteocam-backup-{time.strftime('%Y%m%d_%H%M%S')}.zip"
    )
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(db_copy, DB_MEMBER)
        watermark_dir = Path(config.DATA_DIR) / "watermarks"
        if watermark_dir.is_dir():
            for file in sorted(watermark_dir.glob("*.png")):
                archive.write(file, f"{WATERMARK_PREFIX}{file.name}")
        archive.writestr(MANIFEST_MEMBER, json.dumps({
            "app": "meteocam",
            "version": _app_version(),
            "created_at": to_iso(get_now()),
        }))
    logger.info(f"Backup archive built: {zip_path}")
    return zip_path, tmp_dir


def validate_backup_zip(zip_path: str) -> Tuple[bool, str]:
    """Check that a ZIP is a Meteocam backup we can restore: returns
    (ok, message) and leaves nothing behind but the opened check."""
    try:
        with zipfile.ZipFile(zip_path) as archive:
            names = archive.namelist()
            if DB_MEMBER not in names:
                return False, f"Archive does not contain {DB_MEMBER}"
            with tempfile.TemporaryDirectory(prefix="meteocam_restore_check_") as tmp:
                archive.extract(DB_MEMBER, tmp)
                db_path = os.path.join(tmp, DB_MEMBER)
                conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
                try:
                    tables = {
                        row[0] for row in conn.execute(
                            "SELECT name FROM sqlite_master WHERE type = 'table'"
                        )
                    }
                finally:
                    conn.close()
                if not {"jobs", "captures", "settings"} <= tables:
                    return False, "Database in the archive is missing expected tables"
        return True, "ok"
    except zipfile.BadZipFile:
        return False, "Not a valid ZIP archive"
    except Exception as e:
        return False, f"Could not read the backup: {e}"


def restore_from_zip(zip_path: str) -> dict:
    """Replace the live database (and watermarks) with the archive contents."""
    from ..database import init_db

    ok, message = validate_backup_zip(zip_path)
    if not ok:
        raise ValueError(message)

    live_db = config.DATABASE_PATH

    with tempfile.TemporaryDirectory(prefix="meteocam_restore_") as tmp:
        with zipfile.ZipFile(zip_path) as archive:
            archive.extract(DB_MEMBER, tmp)
            extracted_db = os.path.join(tmp, DB_MEMBER)

            # Checkpoint and drop the WAL sidecar files so the old database is
            # fully contained in the main file
            try:
                conn = sqlite3.connect(live_db)
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.close()
            except sqlite3.Error as e:
                logger.warning(f"WAL checkpoint before restore failed: {e}")
            for suffix in ("-wal", "-shm"):
                sidecar = live_db + suffix
                if os.path.exists(sidecar):
                    try:
                        os.remove(sidecar)
                    except OSError as e:
                        logger.warning(f"Could not remove {sidecar}: {e}")

            # Keep a timestamped copy of the database we are replacing
            previous = f"{live_db}.bak-{time.strftime('%Y%m%d_%H%M%S')}"
            shutil.copyfile(live_db, previous)

            # Replace, retrying briefly: on Windows another connection may
            # still hold the file for a moment.
            last_error = None
            for _ in range(10):
                try:
                    os.replace(extracted_db, live_db)
                    last_error = None
                    break
                except PermissionError as e:
                    last_error = e
                    time.sleep(0.3)
            if last_error:
                raise RuntimeError(f"Could not replace the database file: {last_error}")

            # Restore uploaded watermarks
            watermark_dir = Path(config.DATA_DIR) / "watermarks"
            watermark_dir.mkdir(parents=True, exist_ok=True)
            for name in archive.namelist():
                if name.startswith(WATERMARK_PREFIX) and name.endswith(".png"):
                    member_name = name[len(WATERMARK_PREFIX):]
                    if "/" in member_name or "\\" in member_name or not member_name:
                        continue
                    with archive.open(name) as src, open(watermark_dir / member_name, "wb") as dst:
                        shutil.copyfileobj(src, dst)

    # Bring the schema up to date (restores from older versions migrate here)
    init_db()
    logger.warning(f"Database restored from backup; previous file kept at {previous}")
    return {"restored": True, "previous_database": previous}
