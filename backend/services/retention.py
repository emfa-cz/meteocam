"""
Snapshot retention service — automatically deletes captures older than the
retention window configured on a job.

Retention is opt-in and per-job: `retention_days = 0` (the default) keeps
snapshots forever. When a job sets e.g. `retention_days = 3`, every snapshot
older than 3 days is deleted (file + thumbnail + database row) by a daily sweep
driven from the capture scheduler.

Favourite snapshots are never auto-deleted — marking a snapshot as a favourite
is an explicit "keep this one" signal. Snapshots still needed by a pending
auto-build are protected too, and a job with a video build currently in progress
is skipped so an ffmpeg run can't lose its input frames.
"""
import logging
import threading
from datetime import datetime, timedelta
from typing import Optional

from ..database import get_db, dict_from_row
from ..utils import get_now, to_iso, parse_iso
from ..helpers.file_helpers import (
    delete_capture_file, resolve_capture_path, cleanup_empty_parents,
)
from .thumbnail_generator import delete_thumbnail
from .event_service import add_event
from .notifications import send_event

logger = logging.getLogger(__name__)

# Candidate rows collected per batch. A batch is fully processed (files then
# rows) before the next one is selected, so the candidate list never gets stale.
MAX_DELETES_PER_JOB = 5000

# Safety cap for one job in one sweep. Beyond this the sweep reports itself as
# truncated and is retried shortly: a high-frequency job can produce more
# expired snapshots per day than MAX_DELETES_PER_JOB, and waiting a full day
# for the next sweep would let the backlog grow without bound.
MAX_DELETES_PER_SWEEP = 50000

# Rows removed per write transaction, so the SQLite write lock is never held
# long enough to make a concurrent capture fail with "database is locked".
DELETE_CHUNK_SIZE = 500

_sweep_lock = threading.Lock()
_last_sweep_date = None
_sweep_in_progress = False
# Set when a sweep had to skip a job (build in progress) or hit the per-sweep
# cap: the day is not considered done and the sweep is retried after this
# instant instead of waiting for tomorrow.
_next_sweep_attempt: Optional[datetime] = None

# How long to wait before retrying a sweep that could not handle every job.
RETENTION_RETRY_DELAY = timedelta(minutes=15)


def _captures_base() -> str:
    """Absolute base directory for capture files (imported lazily to avoid a
    circular import with import_service at module load time)."""
    from .import_service import get_captures_path
    return get_captures_path()


def _effective_cutoff(job: dict, now: datetime) -> Optional[datetime]:
    """The instant before which snapshots are eligible for deletion.

    The raw `now - retention_days` boundary is clamped *backward* (to the
    earlier of the two) for jobs with auto-build enabled: a pending build
    covers (last_auto_build_at, now], so deleting those frames would silently
    drop them from the next video. Clamping the other way — moving the cutoff
    forward to last_auto_build_at — deletes everything since the previous
    build instead of everything older than the window, which can wipe days of
    snapshots the user asked to keep.

    Returns None when retention is disabled for the job.
    """
    days = job.get('retention_days') or 0
    if days <= 0:
        return None

    cutoff = now - timedelta(days=days)

    if job.get('auto_build_enabled'):
        last_build = job.get('last_auto_build_at')
        if last_build:
            try:
                pending_from = parse_iso(last_build)
            except (ValueError, TypeError):
                logger.warning(
                    f"Job {job.get('id')}: unparseable last_auto_build_at '{last_build}', "
                    f"applying retention without the auto-build guard"
                )
            else:
                # Never move the cutoff past the start of the pending build
                # window; that would delete frames the next video needs.
                cutoff = min(cutoff, pending_from)

    return cutoff


def get_retention_cutoff(job: dict, now: Optional[datetime] = None) -> Optional[str]:
    """ISO cutoff for a job: captures captured_at < cutoff are expired.

    Returns None when retention is disabled for the job.
    """
    now = now or get_now()
    cutoff = _effective_cutoff(job, now)
    return to_iso(cutoff) if cutoff is not None else None


def get_next_retention_cleanup_at(job: dict, now: Optional[datetime] = None) -> Optional[str]:
    """When this job's snapshots next become eligible for deletion.

    - Nothing to prune yet (no captures, or retention disabled) → None
    - Snapshots are already past the window → the cutoff itself (cleanup is due now)
    - Otherwise → the moment the newest snapshot reaches `retention_days` old
    """
    now = now or get_now()
    cutoff = _effective_cutoff(job, now)
    if cutoff is None:
        return None

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT MIN(captured_at), MAX(captured_at) FROM captures WHERE job_id = ?",
            (job['id'],)
        )
        row = cursor.fetchone()

    if not row or not row[0]:
        return None
    oldest, newest = parse_iso(row[0]), parse_iso(row[1])

    if oldest < cutoff:
        return to_iso(cutoff)
    return to_iso(newest + timedelta(days=job['retention_days']))


def count_expired_captures(job_id: int, cutoff_iso: str) -> int:
    """Number of snapshots a sweep would delete for a job (favourites excluded)."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT COUNT(*) FROM captures
            WHERE job_id = ? AND captured_at < ? AND COALESCE(is_favorite, 0) = 0
        """, (job_id, cutoff_iso))
        return cursor.fetchone()[0]


def _job_has_build_in_progress(cursor, job_id: int) -> bool:
    """True if this job's video build is rendering or waiting in the queue.

    A queued auto-build has no processed-video row yet, so the job's
    auto_build_in_progress flag must be checked as well. Otherwise a cleanup
    that runs while the build waits behind other renders could delete the very
    snapshots it was queued to render.
    """
    cursor.execute(
        "SELECT 1 FROM processed_videos WHERE job_id = ? AND status = 'processing' LIMIT 1",
        (job_id,)
    )
    if cursor.fetchone() is not None:
        return True
    cursor.execute(
        "SELECT 1 FROM jobs WHERE id = ? AND auto_build_in_progress = 1 LIMIT 1",
        (job_id,)
    )
    return cursor.fetchone() is not None


def _job_blocks_retention(cursor, job: dict) -> bool:
    """True when the time-based retention sweep must skip this job for now.

    An auto-build only ever renders frames captured after
    ``last_auto_build_at``, and `_effective_cutoff` never moves the cutoff past
    that instant — so pruning expired snapshots while it runs is safe and is
    exactly the cleanup that frees space for the nightly builds. Treating the
    auto-build as a blocker used to postpone cleanup for as long as the builds
    ran (they start at midnight, the same moment the daily sweep is due).

    A manual build can reference arbitrary old captures, which the cutoff does
    not protect, so it still blocks the sweep.
    """
    if job.get('auto_build_enabled'):
        cursor.execute(
            """SELECT 1 FROM processed_videos
               WHERE job_id = ? AND status = 'processing'
                 AND COALESCE(build_source, 'manual') != 'auto'
               LIMIT 1""",
            (job['id'],)
        )
        return cursor.fetchone() is not None
    return _job_has_build_in_progress(cursor, job['id'])


def _delete_expired_batch(job: dict, cutoff_iso: str, limit: int,
                          captures_base: str) -> tuple:
    """Delete up to `limit` expired snapshots for one job.

    Returns ``(deleted, bytes_freed, skipped)``. ``skipped`` is True when a
    build that needs the frames is running (or queued), in which case nothing
    is deleted and the caller must stop.
    """
    job_id = job['id']
    job_name = job.get('name') or ''

    # Phase 1: short read transaction to collect the candidates
    with get_db() as conn:
        cursor = conn.cursor()

        if _job_blocks_retention(cursor, job):
            logger.info(
                f"Retention: skipping job {job_id} ('{job_name}') — video build in progress"
            )
            return 0, 0, True

        cursor.execute("""
            SELECT id, file_path, file_size FROM captures
            WHERE job_id = ? AND captured_at < ? AND COALESCE(is_favorite, 0) = 0
            ORDER BY captured_at ASC
            LIMIT ?
        """, (job_id, cutoff_iso, limit))
        expired = [dict_from_row(row) for row in cursor.fetchall()]

    if not expired:
        return 0, 0, False

    # Phase 2: delete files and thumbnails with no transaction held
    bytes_freed = 0
    for capture in expired:
        abs_path = resolve_capture_path(capture['file_path'])
        try:
            delete_capture_file(abs_path, delete_thumbnail)
            cleanup_empty_parents(abs_path, captures_base)
        except Exception as e:
            # A missing/unremovable file must not block the row cleanup —
            # the maintenance scan reconciles leftovers.
            logger.error(f"Retention: failed to delete file {abs_path}: {e}")
        bytes_freed += capture['file_size'] or 0

    # Phase 3: remove the rows in committed chunks so no single write
    # transaction stays open long enough to stall a concurrent capture
    for start in range(0, len(expired), DELETE_CHUNK_SIZE):
        chunk = expired[start:start + DELETE_CHUNK_SIZE]
        ids = [c['id'] for c in chunk]
        placeholders = ','.join('?' for _ in ids)
        with get_db() as conn:
            conn.execute(f"DELETE FROM captures WHERE id IN ({placeholders})", ids)

    return len(expired), bytes_freed, False


def purge_expired_captures(job: dict, now: Optional[datetime] = None) -> dict:
    """Delete expired snapshots for a single job.

    Returns {'job_id', 'deleted', 'bytes_freed', 'skipped', 'truncated'}; all
    zero when nothing expired. ``skipped`` reports a job that could not be
    pruned because a build is in progress, ``truncated`` a job whose backlog
    exceeded MAX_DELETES_PER_SWEEP (both tell the sweep to retry later).

    Deliberately split into short transactions with the filesystem work done in
    between: a sweep can touch thousands of files, and holding a SQLite write
    lock across that would make concurrent captures fail with "database is
    locked".
    """
    job_id = job['id']
    now = now or get_now()
    result = {
        'job_id': job_id,
        'deleted': 0,
        'bytes_freed': 0,
        'skipped': False,
        'truncated': False,
    }

    cutoff_iso = get_retention_cutoff(job, now)
    if cutoff_iso is None:
        return result

    captures_base = _captures_base()
    batch_size = min(MAX_DELETES_PER_JOB, MAX_DELETES_PER_SWEEP)
    while result['deleted'] < MAX_DELETES_PER_SWEEP:
        limit = min(batch_size, MAX_DELETES_PER_SWEEP - result['deleted'])
        deleted, bytes_freed, skipped = _delete_expired_batch(
            job, cutoff_iso, limit, captures_base
        )
        if skipped:
            result['skipped'] = True
            break
        if not deleted:
            break
        result['deleted'] += deleted
        result['bytes_freed'] += bytes_freed
        if deleted < limit:
            # The final batch was not full: no expired rows are left.
            break

    if result['deleted'] >= MAX_DELETES_PER_SWEEP:
        # A high-frequency job can produce more expired snapshots than one
        # sweep should delete; ask the caller to come back soon instead of
        # leaving the backlog until tomorrow.
        result['truncated'] = True

    if not result['deleted']:
        return result

    # Recompute (rather than decrement) the cached job stats, so repeated
    # sweeps can't drift away from reality
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT COUNT(*), COALESCE(SUM(file_size), 0) FROM captures WHERE job_id = ?",
            (job_id,)
        )
        remaining_count, remaining_bytes = cursor.fetchone()
        cursor.execute(
            "UPDATE jobs SET capture_count = ?, storage_size = ?, updated_at = ? WHERE id = ?",
            (remaining_count, remaining_bytes, to_iso(now), job_id)
        )

    logger.info(
        f"Retention: deleted {result['deleted']} snapshot(s) "
        f"({result['bytes_freed'] / 1024 / 1024:.1f} MB) older than {job.get('retention_days')} day(s) "
        f"for job {job_id} ('{job['name']}')"
    )
    return result


def purge_job_to_quota(job: dict, now: Optional[datetime] = None) -> dict:
    """Delete the oldest snapshots until a job is back under its storage quota.

    Per-job quota (``storage_quota_mb``, 0 = unlimited). Favourites and frames
    a pending auto-build still needs are never touched; a job with a video
    build in progress is skipped. Returns {'job_id', 'deleted', 'bytes_freed'}.
    """
    result = {'job_id': job['id'], 'deleted': 0, 'bytes_freed': 0}
    quota_mb = int(job.get('storage_quota_mb') or 0)
    if quota_mb <= 0:
        return result

    job_id = job['id']
    quota_bytes = quota_mb * 1024 * 1024

    # Frames a pending auto-build still needs are protected (same rule as the
    # time-based retention window)
    pending_from = None
    if job.get('auto_build_enabled') and job.get('last_auto_build_at'):
        try:
            pending_from = parse_iso(job['last_auto_build_at'])
        except (ValueError, TypeError):
            pending_from = None

    with get_db() as conn:
        cursor = conn.cursor()
        if _job_blocks_retention(cursor, job):
            logger.info(f"Quota: skipping job {job_id} ('{job['name']}') — video build in progress")
            return result

        row = cursor.execute(
            "SELECT COALESCE(SUM(file_size), 0) FROM captures WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        total = row[0] or 0
        if total <= quota_bytes:
            return result

        cursor.execute("""
            SELECT id, file_path, file_size, captured_at FROM captures
            WHERE job_id = ? AND COALESCE(is_favorite, 0) = 0
            ORDER BY captured_at ASC
            LIMIT ?
        """, (job_id, MAX_DELETES_PER_JOB))
        candidates = [dict_from_row(row) for row in cursor.fetchall()]

    if not candidates:
        return result

    to_delete = []
    remaining = total
    for capture in candidates:
        if remaining <= quota_bytes:
            break
        if pending_from:
            try:
                if parse_iso(capture['captured_at']) >= pending_from:
                    continue
            except (ValueError, TypeError):
                pass
        to_delete.append(capture)
        remaining -= capture['file_size'] or 0

    if not to_delete:
        return result

    # Delete files/thumbnails first (no transaction held), then the rows in
    # committed chunks — same pattern as the time-based sweep.
    bytes_freed = 0
    captures_base = _captures_base()
    for capture in to_delete:
        abs_path = resolve_capture_path(capture['file_path'])
        try:
            delete_capture_file(abs_path, delete_thumbnail)
            cleanup_empty_parents(abs_path, captures_base)
        except Exception as e:
            logger.error(f"Quota: failed to delete file {abs_path}: {e}")
        bytes_freed += capture['file_size'] or 0

    for start in range(0, len(to_delete), DELETE_CHUNK_SIZE):
        chunk = to_delete[start:start + DELETE_CHUNK_SIZE]
        ids = [c['id'] for c in chunk]
        placeholders = ','.join('?' for _ in ids)
        with get_db() as conn:
            conn.execute(f"DELETE FROM captures WHERE id IN ({placeholders})", ids)

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT COUNT(*), COALESCE(SUM(file_size), 0) FROM captures WHERE job_id = ?",
            (job_id,)
        )
        remaining_count, remaining_bytes = cursor.fetchone()
        cursor.execute(
            "UPDATE jobs SET capture_count = ?, storage_size = ?, updated_at = ? WHERE id = ?",
            (remaining_count, remaining_bytes, to_iso(now or get_now()), job_id)
        )

    result['deleted'] = len(to_delete)
    result['bytes_freed'] = bytes_freed
    logger.info(
        f"Quota: deleted {result['deleted']} snapshot(s) "
        f"({bytes_freed / 1024 / 1024:.1f} MB) to stay under {quota_mb} MB "
        f"for job {job_id} ('{job['name']}')"
    )
    return result


def _spawn_sweep_thread(now: datetime):
    """Start the sweep on a daemon thread. Indirection kept separate so tests
    can substitute a synchronous runner without patching threading globally."""
    threading.Thread(target=_run_sweep, args=(now,), daemon=True).start()


def check_retention(force: bool = False) -> None:
    """Kick off the daily retention sweep if one is due.

    Runs the sweep on a daemon thread so a job with thousands of expired
    snapshots can never stall the capture scheduler loop. Pass force=True to
    bypass the daily throttle (used by tests).

    A sweep that could not prune every job (a build was in progress, or one
    job's backlog hit MAX_DELETES_PER_SWEEP) is retried after
    RETENTION_RETRY_DELAY instead of being skipped until the next day — the
    daily throttle exists to avoid stacking sweeps, not to postpone cleanup
    by up to 24 hours when the first attempt was blocked.
    """
    global _last_sweep_date, _sweep_in_progress, _next_sweep_attempt

    now = get_now()
    today = now.date()

    with _sweep_lock:
        if _sweep_in_progress:
            return
        if not force and _last_sweep_date == today:
            if _next_sweep_attempt is None or now < _next_sweep_attempt:
                return
        # Claim the day up front so a slow sweep can't be re-triggered while
        # it is still deleting files.
        _sweep_in_progress = True
        _last_sweep_date = today
        _next_sweep_attempt = None

    _spawn_sweep_thread(now)


def _run_sweep(now: datetime) -> list:
    """Delete expired snapshots for every job with retention enabled."""
    global _sweep_in_progress, _next_sweep_attempt

    results = []
    needs_retry = False
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM jobs
                WHERE COALESCE(retention_days, 0) > 0
                  AND status IN ('active', 'sleeping', 'completed')
            """)
            jobs = [dict_from_row(row) for row in cursor.fetchall()]

        for job in jobs:
            try:
                result = purge_expired_captures(job, now)
            except Exception as e:
                logger.error(f"Retention: error pruning job {job.get('id')}: {e}", exc_info=True)
                needs_retry = True
                continue
            if result.get('skipped') or result.get('truncated'):
                needs_retry = True
            if result['deleted']:
                results.append(result)
                # Notification failures must not lose the sweep result
                try:
                    send_event('retention_cleanup', job['name'], job['id'])
                    add_event(
                        f"Retention: deleted {result['deleted']} snapshot(s) older than "
                        f"{job.get('retention_days')} day(s) from '{job['name']}'",
                        "job",
                        {
                            "job_id": job['id'],
                            "deleted": result['deleted'],
                            "retention_days": job.get('retention_days'),
                        }
                    )
                except Exception as e:
                    logger.error(f"Retention: failed to record event for job {job['id']}: {e}")
    except Exception as e:
        logger.error(f"Retention sweep failed: {e}", exc_info=True)
        needs_retry = True
    finally:
        with _sweep_lock:
            _sweep_in_progress = False
            if needs_retry:
                _next_sweep_attempt = get_now() + RETENTION_RETRY_DELAY
                logger.info(
                    f"Retention: some jobs could not be pruned; retrying after "
                    f"{to_iso(_next_sweep_attempt)}"
                )
            else:
                _next_sweep_attempt = None

    return results
