"""Persist recovered video file/thumbnail paths without touching disk files."""
import logging
from typing import Optional, Tuple

from ..database import get_db
from ..helpers.video_path_recovery import recover_video_paths
from .import_service import get_timelapses_path

logger = logging.getLogger(__name__)


def recover_and_persist_video_paths(
    video_id: int,
    file_path: Optional[str],
    thumbnail_path: Optional[str],
    file_size: Optional[int] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Recover and store real paths for one video if the DB points elsewhere.

    Runs filesystem checks/scans and only opens a short DB write transaction
    when something actually changed. Safe to call from a worker thread. If the
    DB write fails the recovered paths are still returned so the current
    playback/download request works; the next call retries persistence.
    """
    videos_path = get_timelapses_path()
    try:
        new_file_path, new_thumb_path = recover_video_paths(
            video_id,
            file_path,
            thumbnail_path,
            videos_path,
            expected_file_size=file_size,
        )
    except Exception as e:
        logger.error("Path recovery scan failed for video %s: %s", video_id, e, exc_info=True)
        return file_path, thumbnail_path
    if (new_file_path, new_thumb_path) == (file_path, thumbnail_path):
        return new_file_path, new_thumb_path

    try:
        with get_db() as conn:
            conn.execute(
                "UPDATE processed_videos SET file_path = ?, thumbnail_path = ? WHERE id = ?",
                (new_file_path, new_thumb_path, video_id),
            )
    except Exception as e:
        logger.error(
            "Could not persist recovered paths for video %s: %s", video_id, e,
            exc_info=True,
        )
        return new_file_path, new_thumb_path
    logger.info(
        "Repaired stored paths for video %s: %r -> %r, thumbnail %r -> %r",
        video_id, file_path, new_file_path, thumbnail_path, new_thumb_path,
    )
    return new_file_path, new_thumb_path


def repair_all_video_paths() -> int:
    """Repair every completed video whose DB paths are missing/partial/stale.

    Intended to run once in the background at startup (and in tests). For
    healthy rows ``recover_video_paths`` takes its fast path (a couple of
    stats, no directory scan) and no DB write happens.
    """
    videos_path = get_timelapses_path()
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, file_path, thumbnail_path, file_size "
            "FROM processed_videos WHERE status = 'completed'"
        ).fetchall()

    updates = []
    for row in rows:
        file_path = row["file_path"]
        thumbnail_path = row["thumbnail_path"]
        file_size = row["file_size"]
        try:
            new_file_path, new_thumb_path = recover_video_paths(
                row["id"],
                file_path,
                thumbnail_path,
                videos_path,
                expected_file_size=file_size,
            )
        except Exception as e:
            logger.error("Path recovery failed for video %s: %s", row["id"], e, exc_info=True)
            continue
        if (new_file_path, new_thumb_path) != (file_path, thumbnail_path):
            updates.append((new_file_path, new_thumb_path, row["id"]))

    if updates:
        with get_db() as conn:
            for new_file_path, new_thumb_path, video_id in updates:
                conn.execute(
                    "UPDATE processed_videos SET file_path = ?, thumbnail_path = ? WHERE id = ?",
                    (new_file_path, new_thumb_path, video_id),
                )
        logger.info("Repaired file paths for %d timelapse video(s) at startup", len(updates))
    return len(updates)
