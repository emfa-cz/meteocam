"""Rename a completed timelapse's display name and on-disk folder/files.

A rename must update both the database and the filesystem without ever copying
multi-hundred-MB video data, blocking the event loop, or leaving the database
pointing at a missing/partial file. All filesystem work is done with atomic
same-directory ``os.rename`` calls (never ``shutil.move``) under a per-video
lock, and every rename can be rolled back if a later step or the DB commit
fails.

Before renaming, stale paths left by previous partial rename attempts are
located read-only (see ``video_path_recovery``). Existing duplicate folders for
the same ``{video_id}_*`` are consolidated into the requested target folder and
stale duplicates are removed only after the database update has committed.
"""
import logging
import os
import threading
import uuid
from typing import Callable, List, Optional

from ..database import get_db
from ..helpers.file_helpers import sanitize_directory_name
from ..helpers.video_path_recovery import (
    KNOWN_VIDEO_EXTS,
    _is_dedicated_video_dir,
    _is_thumb_name,
    _relative_parts,
    _resolve,
    _to_db_path,
    recover_video_paths,
)
from .import_service import get_timelapses_path

logger = logging.getLogger(__name__)

_video_locks = {}
_video_locks_guard = threading.Lock()


class VideoNotFoundError(Exception):
    """The processed video row does not exist."""


class VideoRenameStorageError(Exception):
    """The rename could not be applied safely on disk or in the database."""


def _lock_for(video_id: int) -> threading.Lock:
    with _video_locks_guard:
        lock = _video_locks.get(video_id)
        if lock is None:
            lock = threading.Lock()
            _video_locks[video_id] = lock
        return lock


def _same_path(a: Optional[str], b: Optional[str]) -> bool:
    if not a or not b:
        return not a and not b
    try:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(
            os.path.abspath(b)
        )
    except OSError:
        return False


def _is_nonempty_file(path: Optional[str]) -> bool:
    if not path:
        return False
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


def _is_video_or_thumb_name(name: str) -> bool:
    if _is_thumb_name(name):
        return True
    low = name.lower()
    return any(low.endswith(ext) for ext in KNOWN_VIDEO_EXTS)


def _map_moved_path(path: Optional[str], old_dir: str, new_dir: str) -> Optional[str]:
    """Return where *path* lives after *old_dir* was renamed to *new_dir*."""
    if not path:
        return path
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(old_dir))
    except ValueError:
        return path
    if rel == os.curdir:
        return new_dir
    if rel == os.pardir or rel.startswith(os.pardir + os.sep) or os.path.isabs(rel):
        return path
    return os.path.join(new_dir, rel)


class _DiskRenameJournal:
    """Track reversible atomic renames and clean up replaced leftovers.

    Existing destination files are moved aside to a short temporary name
    (metadata-only rename, never a copy) so they can be restored on rollback
    and removed only after the database commit succeeds.
    """

    def __init__(self) -> None:
        self._undo: List[Callable[[], None]] = []
        self._backups: List[str] = []

    @property
    def has_operations(self) -> bool:
        return bool(self._undo)

    def _backup_path(self, dst: str) -> str:
        parent = os.path.dirname(dst)
        while True:
            candidate = os.path.join(parent, f".mc-old-{uuid.uuid4().hex[:12]}")
            if not os.path.exists(candidate):
                return candidate

    def rename_file(self, src: str, dst: str, allow_replace: bool = False) -> bool:
        src = os.path.normpath(src)
        dst = os.path.normpath(dst)
        if _same_path(src, dst):
            return False
        if not os.path.isfile(src):
            raise FileNotFoundError(src)
        if os.path.exists(dst):
            if not allow_replace:
                raise FileExistsError(dst)
            backup = self._backup_path(dst)
            os.rename(dst, backup)
            self._undo.append(lambda s=backup, d=dst: os.rename(s, d))
            self._backups.append(backup)
        os.rename(src, dst)
        self._undo.append(lambda s=dst, d=src: os.rename(s, d))
        return True

    def rename_dir(self, src: str, dst: str) -> None:
        if os.path.exists(dst):
            raise FileExistsError(dst)
        os.rename(src, dst)
        self._undo.append(lambda s=dst, d=src: os.rename(s, d))

    def mkdir(self, path: str) -> None:
        os.mkdir(path)
        self._undo.append(lambda p=path: os.rmdir(p))

    def rollback(self) -> None:
        for undo in reversed(self._undo):
            try:
                undo()
            except Exception as e:
                logger.error(f"Could not undo timelapse disk rename step: {e}")
        self._undo.clear()
        self._backups.clear()

    def cleanup_backups(self) -> None:
        for backup in self._backups:
            try:
                os.remove(backup)
            except FileNotFoundError:
                pass
            except OSError as e:
                logger.warning(f"Could not remove replaced timelapse copy {backup}: {e}")
        self._backups.clear()
        self._undo.clear()


class _DiskRenameResult:
    def __init__(
        self,
        file_path: Optional[str],
        thumbnail_path: Optional[str],
        journal: Optional[_DiskRenameJournal] = None,
        target_dir: Optional[str] = None,
        target_file_abs: Optional[str] = None,
        target_thumb_abs: Optional[str] = None,
    ) -> None:
        self.file_path = file_path
        self.thumbnail_path = thumbnail_path
        self.journal = journal
        self.target_dir = target_dir
        self.target_file_abs = target_file_abs
        self.target_thumb_abs = target_thumb_abs


def _rename_on_disk(
    video_id: int,
    file_path: Optional[str],
    thumbnail_path: Optional[str],
    file_size: Optional[int],
    videos_path: str,
    sanitized_name: str,
    migrate_legacy: bool = True,
) -> _DiskRenameResult:
    """Rename the actual folder/files for *video_id* to *sanitized_name*.

    Returns updated DB-relative paths and a journal that the caller must either
    roll back (if the DB update fails) or clean up after commit. When no video
    file exists on disk nothing is changed and the recovered paths are returned.
    """
    videos_path = os.path.normpath(videos_path)
    recovered_file, recovered_thumb = recover_video_paths(
        video_id,
        file_path,
        thumbnail_path,
        videos_path,
        expected_file_size=file_size,
    )
    video_abs = _resolve(recovered_file, videos_path) if recovered_file else ""
    if not _is_nonempty_file(video_abs):
        return _DiskRenameResult(recovered_file, recovered_thumb)

    thumb_abs = _resolve(recovered_thumb, videos_path) if recovered_thumb else ""
    if thumb_abs and (not _is_nonempty_file(thumb_abs) or _same_path(thumb_abs, video_abs)):
        thumb_abs = ""

    ext = os.path.splitext(video_abs)[1] or ".mp4"
    target_file_name = f"{sanitized_name}{ext}"
    thumb_ext = os.path.splitext(thumb_abs)[1].lower() if thumb_abs else ".webp"
    target_thumb_name = f"{sanitized_name}_thumb{thumb_ext or '.webp'}"
    source_dir = os.path.dirname(os.path.normpath(video_abs))
    is_dedicated = _is_dedicated_video_dir(source_dir, video_id, videos_path)

    if not is_dedicated and not migrate_legacy:
        # Startup reconciliation only fixes per-video folders left stale by an
        # app-only rename; legacy flat layouts are migrated only on request.
        return _DiskRenameResult(recovered_file, recovered_thumb)

    parent_dir = os.path.dirname(source_dir) if is_dedicated else source_dir
    target_dir = os.path.join(parent_dir, f"{video_id}_{sanitized_name}")
    target_video_abs = os.path.join(target_dir, target_file_name)
    target_thumb_abs = os.path.join(target_dir, target_thumb_name) if thumb_abs else None

    journal = _DiskRenameJournal()
    try:
        if _same_path(source_dir, target_dir):
            journal.rename_file(video_abs, target_video_abs, allow_replace=True)
            if thumb_abs:
                journal.rename_file(thumb_abs, target_thumb_abs, allow_replace=True)
        elif is_dedicated and not os.path.exists(target_dir):
            # Atomic folder rename on the same parent/filesystem moves the
            # whole folder (video, thumbnail, extras) without copying data.
            folder_renamed = False
            try:
                journal.rename_dir(source_dir, target_dir)
                folder_renamed = True
            except OSError as e:
                # Some SMB/NFS mounts refuse directory renames (EBUSY/EPERM)
                # even within the same share. Never fall back to shutil.move
                # (which would copy hundreds of MB and block); create the
                # target folder and rename the selected files individually.
                logger.warning(
                    f"Folder rename failed for video {video_id} ({e}); "
                    "falling back to per-file renames"
                )
            if folder_renamed:
                moved_video = _map_moved_path(video_abs, source_dir, target_dir)
                journal.rename_file(moved_video, target_video_abs, allow_replace=True)
                if thumb_abs:
                    moved_thumb = _map_moved_path(thumb_abs, source_dir, target_dir)
                    journal.rename_file(moved_thumb, target_thumb_abs, allow_replace=True)
            else:
                if os.path.exists(target_dir) and not os.path.isdir(target_dir):
                    raise NotADirectoryError(target_dir)
                if not os.path.exists(target_dir):
                    journal.mkdir(target_dir)
                journal.rename_file(video_abs, target_video_abs, allow_replace=True)
                if thumb_abs:
                    journal.rename_file(thumb_abs, target_thumb_abs, allow_replace=True)
        else:
            # Target folder already exists (recovering a partial old rename)
            # or the source is a legacy flat layout; move the selected files
            # into the target folder individually.
            if os.path.exists(target_dir) and not os.path.isdir(target_dir):
                raise NotADirectoryError(target_dir)
            if not os.path.exists(target_dir):
                journal.mkdir(target_dir)
            journal.rename_file(video_abs, target_video_abs, allow_replace=True)
            if thumb_abs:
                journal.rename_file(thumb_abs, target_thumb_abs, allow_replace=True)
    except Exception:
        journal.rollback()
        raise

    new_file_path = _to_db_path(target_video_abs, videos_path)
    new_thumb_path = (
        _to_db_path(target_thumb_abs, videos_path) if target_thumb_abs else None
    )
    return _DiskRenameResult(
        new_file_path,
        new_thumb_path,
        journal=journal,
        target_dir=target_dir,
        target_file_abs=target_video_abs,
        target_thumb_abs=target_thumb_abs,
    )


def _remove_stale_files_in_dir(directory: str, keep=None) -> bool:
    keep = keep or set()
    removed = False
    try:
        entries = list(os.scandir(directory))
    except OSError as e:
        logger.warning(f"Could not clean leftover files in {directory}: {e}")
        return False
    for entry in entries:
        try:
            if not entry.is_file() or not _is_video_or_thumb_name(entry.name):
                continue
        except OSError:
            continue
        if os.path.normcase(os.path.abspath(entry.path)) in keep:
            continue
        try:
            os.remove(entry.path)
            removed = True
            logger.info(f"Removed stale duplicate timelapse file: {entry.path}")
        except OSError as e:
            logger.warning(f"Could not remove stale duplicate {entry.path}: {e}")
    return removed


def _list_child_dirs(directory: str, cache: Optional[dict] = None):
    """Return ``[(path, name), ...]`` for sub-directories of *directory*.

    A cache shared across one maintenance pass turns repeated parent scans
    into a single directory listing per job folder, keeping startup cheap even
    on network mounts with many timelapses.
    """
    key = None
    if cache is not None:
        try:
            key = os.path.normcase(os.path.abspath(directory))
        except OSError:
            key = None
        if key is not None and key in cache:
            return cache[key]
    dirs = []
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                try:
                    if entry.is_dir():
                        dirs.append((entry.path, entry.name))
                except OSError:
                    continue
    except OSError:
        dirs = []
    if key is not None:
        cache[key] = dirs
    return dirs


def _cleanup_stale_leftovers(
    video_id: int,
    target_dir: str,
    target_file_abs: Optional[str],
    target_thumb_abs: Optional[str],
    videos_path: str,
    dir_cache: Optional[dict] = None,
) -> bool:
    """Best-effort removal of duplicate files/folders after a committed rename.

    Returns True when at least one stale file or folder was removed.
    """
    removed = False
    try:
        keep = {
            os.path.normcase(os.path.abspath(p))
            for p in (target_file_abs, target_thumb_abs)
            if p
        }
        if _remove_stale_files_in_dir(target_dir, keep=keep):
            removed = True

        # Remove old duplicate {video_id}_* folders left in the same job folder.
        # Restrict to a nested per-video folder so a root-level job folder that
        # happens to share the numeric prefix can never be touched.
        parts = _relative_parts(target_dir, videos_path)
        if not parts or len(parts) < 2:
            return removed
        if not os.path.basename(os.path.normpath(target_dir)).startswith(
            f"{video_id}_"
        ):
            return removed
        parent = os.path.dirname(os.path.normpath(target_dir))
        prefix = f"{video_id}_"
        for entry_path, entry_name in _list_child_dirs(parent, dir_cache):
            if not entry_name.startswith(prefix):
                continue
            if _same_path(entry_path, target_dir):
                continue
            if not os.path.isdir(entry_path):
                continue
            if _remove_stale_files_in_dir(entry_path):
                removed = True
            try:
                os.rmdir(entry_path)
                removed = True
            except OSError:
                pass
    except Exception as e:
        logger.warning(f"Stale cleanup after renaming video {video_id} failed: {e}")
    return removed


def _update_video_record(
    video_id: int,
    new_name: str,
    file_path: Optional[str],
    thumbnail_path: Optional[str],
) -> None:
    try:
        with get_db() as conn:
            cursor = conn.execute(
                "UPDATE processed_videos SET name = ?, file_path = ?, "
                "thumbnail_path = ? WHERE id = ?",
                (new_name, file_path, thumbnail_path, video_id),
            )
            if cursor.rowcount == 0:
                raise VideoNotFoundError("Video not found")
    except VideoNotFoundError:
        raise
    except Exception as e:
        logger.error(f"Failed to save rename for video {video_id}: {e}")
        raise VideoRenameStorageError(
            f"Could not save the new name and paths in the database: {e}"
        ) from e


def perform_video_rename(
    video_id: int,
    new_name: str,
    sanitized_name: str,
    migrate_legacy: bool = True,
    cleanup_unchanged: bool = True,
    cleanup_cache: Optional[dict] = None,
) -> bool:
    """Rename in DB and on disk atomically per video; return True if changed.

    Raises ``VideoNotFoundError`` when the row does not exist and
    ``VideoRenameStorageError`` when disk or DB persistence fails (the disk
    state is rolled back to the previous paths in that case). When
    *cleanup_unchanged* is true, re-saving the current name still removes
    stale duplicate folders/files left behind by older rename attempts.
    """
    with _lock_for(video_id):
        videos_path = os.path.normpath(get_timelapses_path())
        with get_db() as conn:
            row = conn.execute(
                "SELECT name, file_path, thumbnail_path, file_size, status "
                "FROM processed_videos WHERE id = ?",
                (video_id,),
            ).fetchone()
        if not row:
            raise VideoNotFoundError("Video not found")

        old_name = row["name"]
        old_file = row["file_path"]
        old_thumb = row["thumbnail_path"]
        file_size = row["file_size"]
        status = row["status"]

        new_file = old_file
        new_thumb = old_thumb
        journal = None
        target_dir = None
        target_file_abs = None
        target_thumb_abs = None

        if status == "completed":
            try:
                result = _rename_on_disk(
                    video_id,
                    old_file,
                    old_thumb,
                    file_size,
                    videos_path,
                    sanitized_name,
                    migrate_legacy=migrate_legacy,
                )
            except Exception as e:
                logger.error(
                    f"Failed to rename video {video_id} on disk: {e}",
                    exc_info=True,
                )
                detail = getattr(e, "strerror", None) or e
                raise VideoRenameStorageError(
                    f"Could not rename the timelapse files on disk: {detail}"
                ) from e
            new_file = result.file_path
            new_thumb = result.thumbnail_path
            journal = result.journal
            target_dir = result.target_dir
            target_file_abs = result.target_file_abs
            target_thumb_abs = result.target_thumb_abs
        else:
            # A video still being built writes to its current path; renaming
            # only the display name avoids invalidating the active encoder.
            pass

        changed = (new_name, new_file, new_thumb) != (old_name, old_file, old_thumb)
        disk_ops = journal is not None and journal.has_operations
        if changed:
            try:
                _update_video_record(video_id, new_name, new_file, new_thumb)
            except Exception:
                if journal is not None:
                    journal.rollback()
                raise
        elif not disk_ops and not (cleanup_unchanged and target_dir):
            return False

        cleaned = False
        if journal is not None:
            journal.cleanup_backups()
        if target_dir is not None and (changed or disk_ops or cleanup_unchanged):
            cleaned = _cleanup_stale_leftovers(
                video_id,
                target_dir,
                target_file_abs,
                target_thumb_abs,
                videos_path,
                dir_cache=cleanup_cache,
            )

        if old_name != new_name:
            logger.info(f"Renamed video {video_id}: '{old_name}' -> '{new_name}'")
        if (new_file, new_thumb) != (old_file, old_thumb):
            logger.info(
                f"Updated video {video_id} disk paths: "
                f"{old_file!r} -> {new_file!r}, "
                f"thumbnail {old_thumb!r} -> {new_thumb!r}"
            )
        return changed or disk_ops or cleaned


def reconcile_all_video_disk_names() -> int:
    """Sync disk folder/file names with display names for completed videos.

    Repairs videos renamed by an earlier metadata-only version so their
    on-disk folder and files match the name shown in the app again. Only
    already per-video ``{video_id}_*`` folders are normalized; legacy flat
    layouts are left alone until explicitly renamed. Runs in the startup
    maintenance worker and never raises for a single broken row.
    """
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, name FROM processed_videos "
            "WHERE status = 'completed' AND name IS NOT NULL AND name != ''"
        ).fetchall()

    repaired = 0
    cleanup_cache: dict = {}
    for row in rows:
        sanitized = sanitize_directory_name(row["name"] or "")
        if not sanitized:
            continue
        try:
            if perform_video_rename(
                row["id"],
                row["name"],
                sanitized,
                migrate_legacy=False,
                cleanup_unchanged=True,
                cleanup_cache=cleanup_cache,
            ):
                repaired += 1
        except VideoNotFoundError:
            continue
        except Exception as e:
            logger.error(
                f"Startup disk-name reconcile failed for video {row['id']}: {e}",
                exc_info=True,
            )
    if repaired:
        logger.info(
            f"Reconciled on-disk names/paths for {repaired} timelapse video(s)"
        )
    return repaired
