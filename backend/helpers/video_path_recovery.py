"""Recover a completed video's real file paths after a prior partial rename.

Renaming a timelapse must only update display metadata in the database. Earlier
versions moved the video folder/files on disk inside the rename request, which
could leave the database pointing at a missing or partial copy (especially on
cross-device/network mounts) or block the whole server while copying hundreds
of megabytes.

These helpers locate the actual file on disk without modifying the filesystem
so the database can be pointed back at a complete copy:

* the exact DB path is trusted when it exists with the expected size;
* otherwise ``{video_id}_*`` folders under the job/timelapse tree are scanned;
* when several copies exist (e.g. an interrupted copy), a file matching the
  recorded ``file_size`` is preferred, then the largest non-empty file;
* legacy layouts (file beside the job folder or directly at the timelapses
  root) are only matched by the exact old filename unless the directory is
  clearly this video's own ``{video_id}_*`` folder, so a sibling video can
  never be adopted by mistake.
"""
import logging
import os
from typing import List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

KNOWN_VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".webm", ".m4v", ".avi")


def _resolve(path: Optional[str], videos_path: str) -> str:
    if not path:
        return ""
    if os.path.isabs(path):
        return os.path.normpath(path)
    return os.path.normpath(os.path.join(videos_path, path))


def _to_db_path(path: Optional[str], videos_path: str) -> Optional[str]:
    if not path:
        return None
    try:
        return os.path.relpath(path, videos_path)
    except ValueError:
        return path


def _is_thumb_name(name: str) -> bool:
    low = name.lower()
    return (
        low.endswith("_thumb.jpg")
        or low.endswith("_thumb.jpeg")
        or low.endswith("_thumb.webp")
    )


def _is_valid_file(path: Optional[str]) -> bool:
    if not path:
        return False
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


def is_intact_video_file(path: str, expected_size: Optional[int] = None) -> bool:
    """Return True when *path* exists and looks like the complete video file."""
    if not path:
        return False
    try:
        if not os.path.isfile(path):
            return False
        size = os.path.getsize(path)
    except OSError:
        return False
    if size <= 0:
        return False
    if expected_size and expected_size > 0 and size != expected_size:
        return False
    return True


def _video_score(
    path: str,
    expected_size: Optional[int],
    old_basename: str,
) -> Optional[Tuple[int, int, int, int]]:
    try:
        if not os.path.isfile(path):
            return None
        size = os.path.getsize(path)
    except OSError:
        return None
    if size <= 0:
        return None
    exact = 1 if expected_size and expected_size > 0 and size == expected_size else 0
    name_match = 1 if old_basename and os.path.basename(path) == old_basename else 0
    return (exact, 1, size, name_match)


def _relative_parts(path: str, root: str) -> Optional[List[str]]:
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        return None
    if rel == os.curdir:
        return []
    if rel == os.pardir or rel.startswith(os.pardir + os.sep) or os.path.isabs(rel):
        return None
    return [part for part in rel.split(os.sep) if part and part != os.curdir]


def _is_dedicated_video_dir(directory: str, video_id: int, videos_path: str) -> bool:
    """True for a per-video folder nested under a job folder, e.g.
    ``{job_id}_{job}/{video_id}_{name}``.

    A one-level folder whose numeric prefix happens to match the video ID is
    usually a job folder (legacy layouts keep the file directly inside it), so
    it is not trusted as a per-video folder.
    """
    if not directory:
        return False
    base = os.path.basename(os.path.normpath(directory))
    if not base.startswith(f"{video_id}_"):
        return False
    parts = _relative_parts(directory, videos_path)
    if parts is None:
        # DB stored an absolute path outside the timelapses root; the explicit
        # id_ prefix is the only available signal.
        return True
    return len(parts) >= 2


def _is_video_candidate_name(name: str, old_ext: str) -> bool:
    if _is_thumb_name(name):
        return False
    low = name.lower()
    if old_ext and low.endswith(old_ext.lower()):
        return True
    return any(low.endswith(ext) for ext in KNOWN_VIDEO_EXTS)


def _looks_like_root_video_folder(
    directory: str,
    prefix: str,
    old_basename: str,
    old_ext: str,
) -> bool:
    """Identify a legacy root-level per-video folder without mistaking a job
    folder that happens to share the same numeric prefix.

    Such a folder has no sub-folders and is accepted when it contains the old
    filename, a file matching the folder's display-name suffix, or a sole video
    file (the common state left by an interrupted rename of a flat file).
    """
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return False
    video_names = []
    for entry in entries:
        try:
            if entry.is_dir():
                return False
            if entry.is_file() and _is_video_candidate_name(entry.name, old_ext):
                video_names.append(entry.name)
        except OSError:
            continue
    if not video_names:
        return False
    if old_basename and old_basename in video_names:
        return True
    suffix = os.path.basename(os.path.normpath(directory))[len(prefix):]
    for name in video_names:
        if os.path.splitext(name)[0] == suffix:
            return True
    return len(video_names) == 1


def _candidate_dirs(
    video_id: int,
    old_file_abs: str,
    videos_path: str,
) -> List[Tuple[str, bool]]:
    """Return ``(directory, dedicated_to_video)`` candidates, de-duplicated.

    A directory is "dedicated" when it is this video's own ``{video_id}_*``
    folder: any video file inside belongs to this video. Non-dedicated
    directories (a legacy job folder or the root) are only searched for the
    exact old filename to avoid touching sibling videos.
    """
    prefix = f"{video_id}_"
    old_dir = os.path.dirname(old_file_abs) if old_file_abs else ""
    old_basename = os.path.basename(old_file_abs) if old_file_abs else ""
    old_ext = os.path.splitext(old_basename)[1].lower()
    videos_root = os.path.normpath(videos_path)

    dirs: List[Tuple[str, bool]] = []
    seen = set()

    def add(path: str, dedicated: bool) -> None:
        if not path:
            return
        try:
            norm = os.path.normcase(os.path.abspath(path))
        except OSError:
            return
        if norm in seen or not os.path.isdir(path):
            return
        seen.add(norm)
        dirs.append((path, dedicated))

    def scan_children(parent: str) -> None:
        try:
            entries = list(os.scandir(parent))
        except OSError:
            return
        for entry in entries:
            try:
                if entry.is_dir() and entry.name.startswith(prefix):
                    add(entry.path, True)
            except OSError:
                continue

    old_dir_is_video_folder = _is_dedicated_video_dir(old_dir, video_id, videos_root)
    job_dir = ""
    if old_dir:
        add(old_dir, old_dir_is_video_folder)
        if old_dir != videos_root:
            if old_dir_is_video_folder:
                job_dir = os.path.dirname(old_dir)
            else:
                # The path may be a legacy job folder with the file directly
                # inside it, or a stale folder; scan for per-video folders
                # nested below it as well.
                job_dir = old_dir
        if job_dir:
            add(job_dir, False)
            scan_children(job_dir)

    # The job folder itself may have moved or the DB path may be legacy/empty;
    # scan the top two levels of the timelapses tree for this video's folders.
    try:
        root_entries = list(os.scandir(videos_root))
    except OSError:
        root_entries = []
    for top in root_entries:
        try:
            if not top.is_dir():
                continue
        except OSError:
            continue
        scan_children(top.path)
        if not top.name.startswith(prefix):
            continue
        try:
            norm_top = os.path.normcase(os.path.abspath(top.path))
        except OSError:
            continue
        if norm_top in seen:
            continue
        if job_dir and norm_top == os.path.normcase(os.path.abspath(job_dir)):
            continue
        if _looks_like_root_video_folder(
            top.path, prefix, old_basename, old_ext,
        ):
            add(top.path, True)
    return dirs


def _pick_video(
    candidate_dirs: Sequence[Tuple[str, bool]],
    old_basename: str,
    old_ext: str,
    expected_size: Optional[int],
) -> Tuple[Optional[str], List[str]]:
    best_path: Optional[str] = None
    best_score = None
    seen_files = set()
    all_dirs = [d for d, _ in candidate_dirs]
    for directory, dedicated in candidate_dirs:
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        for entry in entries:
            try:
                if not entry.is_file():
                    continue
            except OSError:
                continue
            if not _is_video_candidate_name(entry.name, old_ext):
                continue
            if not dedicated and entry.name != old_basename:
                continue
            norm = os.path.normcase(os.path.abspath(entry.path))
            if norm in seen_files:
                continue
            seen_files.add(norm)
            score = _video_score(entry.path, expected_size, old_basename)
            if score is None:
                continue
            if best_score is None or score > best_score:
                best_score = score
                best_path = os.path.normpath(entry.path)
    return best_path, all_dirs


def _pick_thumbnail(
    chosen_video_abs: str,
    old_thumb_abs: str,
    candidate_dirs: Sequence[Tuple[str, bool]],
    video_id: int,
) -> Optional[str]:
    video_dir = os.path.dirname(chosen_video_abs)
    stem = os.path.splitext(os.path.basename(chosen_video_abs))[0]

    # 1. Standard thumbnail beside the chosen video: <video stem>_thumb.webp,
    #    falling back to legacy JPEG thumbnails.
    for suffix in ("_thumb.webp", "_thumb.jpg", "_thumb.jpeg"):
        exact_same_dir = os.path.join(video_dir, f"{stem}{suffix}")
        if _is_valid_file(exact_same_dir):
            return os.path.normpath(exact_same_dir)

    # 2. Existing DB thumbnail if it still points at a valid image.
    if _is_valid_file(old_thumb_abs):
        return os.path.normpath(old_thumb_abs)

    # 3. The old thumbnail's filename beside the chosen video (the file/video
    #    may have been renamed while the thumbnail kept its old name).
    old_thumb_name = os.path.basename(old_thumb_abs) if old_thumb_abs else ""
    if old_thumb_name and _is_thumb_name(old_thumb_name):
        sibling_old_thumb = os.path.join(video_dir, old_thumb_name)
        if _is_valid_file(sibling_old_thumb):
            return os.path.normpath(sibling_old_thumb)

    # 4. Any valid thumbnail inside folders dedicated to this video id. Never
    #    scan a shared legacy job folder for arbitrary thumbnails: that could
    #    pick a sibling video's thumbnail.
    same_norm = os.path.normcase(os.path.abspath(video_dir))
    dedicated_dirs = []
    seen_dirs = set()
    for directory, dedicated in candidate_dirs:
        if not dedicated:
            continue
        try:
            norm = os.path.normcase(os.path.abspath(directory))
        except OSError:
            continue
        if norm in seen_dirs:
            continue
        seen_dirs.add(norm)
        dedicated_dirs.append((directory, norm == same_norm))

    best_thumb = None
    best_key = None
    for directory, is_same_dir in dedicated_dirs:
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        for entry in entries:
            if not _is_thumb_name(entry.name):
                continue
            try:
                if not entry.is_file():
                    continue
                size = os.path.getsize(entry.path)
            except OSError:
                continue
            if size <= 0:
                continue
            key = (1 if is_same_dir else 0, size)
            if best_key is None or key > best_key:
                best_key = key
                best_thumb = os.path.normpath(entry.path)
    return best_thumb


def recover_video_paths(
    video_id: int,
    file_path: Optional[str],
    thumbnail_path: Optional[str],
    videos_path: str,
    expected_file_size: Optional[int] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Return ``(file_path, thumbnail_path)`` pointing at real files if found.

    Never moves, renames or deletes anything on disk. If the current DB paths
    are already intact they are returned unchanged (fast path, no directory
    scan).
    """
    old_abs = _resolve(file_path, videos_path)
    old_thumb_abs = _resolve(thumbnail_path, videos_path)
    old_basename = os.path.basename(old_abs) if old_abs else ""
    old_ext = os.path.splitext(old_basename)[1].lower()

    if is_intact_video_file(old_abs, expected_file_size):
        if thumbnail_path and _is_valid_file(old_thumb_abs):
            return file_path, thumbnail_path
        same_dir = os.path.dirname(old_abs)
        candidate_dirs: List[Tuple[str, bool]] = [(
            same_dir,
            _is_dedicated_video_dir(same_dir, video_id, videos_path),
        )]
        # The video is fine but its thumbnail path is dead. A partial rename
        # may have moved the thumbnail into another {video_id}_* folder, so
        # fall back to the same read-only scan used for a missing video.
        candidate_dirs.extend(
            entry for entry in _candidate_dirs(video_id, old_abs, videos_path)
            if os.path.normcase(os.path.abspath(entry[0]))
            != os.path.normcase(os.path.abspath(same_dir))
        )
        thumb = _pick_thumbnail(
            old_abs,
            old_thumb_abs,
            candidate_dirs,
            video_id,
        )
        if thumb:
            new_thumb_path = _to_db_path(thumb, videos_path)
            if new_thumb_path != thumbnail_path:
                logger.info(
                    "Recovered thumbnail for video %s: %r -> %r",
                    video_id, thumbnail_path, new_thumb_path,
                )
            return file_path, new_thumb_path
        return file_path, thumbnail_path

    candidate_dirs = _candidate_dirs(video_id, old_abs, videos_path)
    chosen_video, _ = _pick_video(
        candidate_dirs, old_basename, old_ext, expected_file_size,
    )
    if not chosen_video:
        return file_path, thumbnail_path

    chosen_thumb = _pick_thumbnail(
        chosen_video, old_thumb_abs, candidate_dirs, video_id,
    )

    new_file_path = _to_db_path(chosen_video, videos_path)
    new_thumb_path = (
        _to_db_path(chosen_thumb, videos_path)
        if chosen_thumb
        else thumbnail_path
    )
    if new_file_path != file_path or new_thumb_path != thumbnail_path:
        logger.info(
            "Recovered video %s paths: file_path=%r -> %r, thumbnail_path=%r -> %r",
            video_id, file_path, new_file_path, thumbnail_path, new_thumb_path,
        )
    return new_file_path, new_thumb_path
