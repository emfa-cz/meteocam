"""
Capture scheduler service - manages automatic image captures for all active jobs
REFACTORED: Uses context-aware job_state calculator
"""
import threading
import time
from typing import Dict
from datetime import datetime
import logging
from concurrent.futures import ThreadPoolExecutor

from .. import config
from ..database import get_db, dict_from_row
from ..utils import get_now, to_iso, parse_iso
from .image_capture import capture_image
from .job_state import calculate_job_state, should_execute_capture
from .disk_guard import disk_is_low
from .notifications import send_event
from .auto_builder import check_auto_builds, reset_stuck_auto_builds
from .retention import check_retention
from .event_service import add_event

logger = logging.getLogger(__name__)


class CaptureScheduler:
    """Background service to schedule and execute captures for all active jobs"""
    
    def __init__(self):
        self.running = False
        self.thread = None
        self.scheduled_captures: Dict[int, datetime] = {}  # job_id -> next scheduled capture time (in-memory queue)
        self.failure_counts: Dict[int, int] = {}  # Track consecutive failures per job
        # job_id -> (monotonic start time, job name); prevents duplicate
        # captures of the same job while one is running.
        self.captures_in_progress: Dict[int, tuple] = {}
        self.executor = ThreadPoolExecutor(
            max_workers=max(2, config.CAPTURE_MAX_WORKERS),
            thread_name_prefix="capture-worker",
        )  # Parallel capture execution
        self._lock = threading.Lock()  # Lock for thread-safe operations on shared data
        self.stale_notified: set = set()  # job_ids already alerted as stale (cleared on a fresh capture)
        self.disk_low_notified = False  # storage-guard alert fired for the current low-space episode

    def _capture_stuck_after_seconds(self) -> float:
        """How long an in-progress marker may live before it is abandoned.

        A normal capture is bounded by FFMPEG_TIMEOUT (plus
        YOUTUBE_RESOLVE_TIMEOUT for a YouTube source) and the short bookkeeping
        work after it. Anything older than twice that means the worker never
        reached its cleanup — e.g. it was killed by the kernel (OOM) or the
        thread died mid-write.
        """
        timeout = max(config.FFMPEG_TIMEOUT, 1) + max(config.YOUTUBE_RESOLVE_TIMEOUT, 0)
        return max(300.0, 2.0 * timeout)

    def _is_capture_stuck(self, started_monotonic: float) -> bool:
        return (time.monotonic() - started_monotonic) > self._capture_stuck_after_seconds()

    def is_capture_in_progress(self, job_id: int) -> bool:
        """Check if a capture is currently in progress for a given job.

        A marker older than the stuck-capture window is ignored (and reclaimed
        by the scheduler loop) so a crashed worker cannot block a job forever.
        """
        with self._lock:
            entry = self.captures_in_progress.get(job_id)
            if entry is None:
                return False
            return not self._is_capture_stuck(entry[0])

    def _mark_capture_started(self, job: dict) -> None:
        with self._lock:
            self.captures_in_progress[job['id']] = (time.monotonic(), job.get('name') or '')

    def _mark_capture_finished(self, job_id: int) -> None:
        with self._lock:
            self.captures_in_progress.pop(job_id, None)

    def _reclaim_stuck_captures(self) -> None:
        """Release in-progress markers left behind by a worker that never
        reached its cleanup.

        Without this a single failed finalization (exception while writing the
        schedule back to SQLite, a killed thread, ...) leaves the job marked
        'in progress' forever: the scheduler silently skips every subsequent
        capture for it, the UI still shows the job as Active with a fresh
        'Next Capture', and only restarting the whole service clears it. This
        reclaims those markers so capturing resumes on its own.
        """
        with self._lock:
            stuck = [
                (job_id, name, time.monotonic() - started)
                for job_id, (started, name) in self.captures_in_progress.items()
                if self._is_capture_stuck(started)
            ]
            for job_id, _name, _age in stuck:
                self.captures_in_progress.pop(job_id, None)

        for job_id, name, age in stuck:
            logger.error(
                f"Reclaiming stuck capture for job {job_id} ({name}): "
                f"no worker finished it for {age / 60:.1f} min; a new capture will be attempted"
            )
            try:
                add_event(
                    f"Stuck capture for '{name}' recovered - a new snapshot will be attempted",
                    "system",
                    {"job_id": job_id, "stuck_minutes": round(age / 60)},
                )
            except Exception as e:
                logger.error(f"Could not record stuck-capture event for job {job_id}: {e}")
    
    def start(self):
        """Start the scheduler thread"""
        if self.running:
            logger.warning("Scheduler already running")
            return
        
        # Hydrate in-memory queue from database on startup
        self._hydrate_from_database()
        
        # Clear any auto-build flags left by a previous crash
        reset_stuck_auto_builds()
        
        self.running = True
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()
        logger.info(f"Capture scheduler started with {len(self.scheduled_captures)} jobs in queue")
    
    def stop(self):
        """Stop the scheduler thread"""
        self.running = False
        if self.thread:
            self.thread.join(timeout=5)
        self.executor.shutdown(wait=True, cancel_futures=False)
        logger.info("Capture scheduler stopped")
    
    def is_running(self):
        """Check if scheduler is running"""
        return self.running
    
    def _run_loop(self):
        """Main scheduler loop - paces itself with the fastest active interval
        (10 s cycle by default, shorter when a job captures faster than that)."""
        while self.running:
            try:
                self._check_and_capture()
            except Exception as e:
                logger.error(f"Error in scheduler loop: {e}", exc_info=True)
            
            time.sleep(self._loop_sleep_seconds())

    def _loop_sleep_seconds(self) -> float:
        """How long to wait before the next scheduling pass.

        Jobs can capture as often as every 0.1 s (`interval_seconds` accepts
        decimals), so a fixed 10 s cycle would silently round those captures
        up. Sleep about half of the shortest active interval instead, clamped
        to 0.1–10 s to bound the extra check load."""
        try:
            with get_db() as conn:
                row = conn.execute(
                    "SELECT MIN(interval_seconds) FROM jobs WHERE status = 'active'"
                ).fetchone()
            if row and row[0]:
                return max(0.1, min(10.0, float(row[0]) / 2))
        except Exception as e:
            logger.debug(f"Could not read the shortest interval: {e}")
        return 10.0
    
    def _hydrate_from_database(self):
        """Load all active/sleeping jobs and their schedules into memory on startup"""
        now = get_now()
        
        with get_db() as conn:
            cursor = conn.cursor()
            # Get all jobs that might need scheduling (not disabled/completed)
            cursor.execute("""
                SELECT * FROM jobs
                WHERE status IN ('active', 'sleeping')
                AND datetime(start_datetime) <= datetime(?)
            """, (to_iso(now),))
            
            jobs = [dict_from_row(row) for row in cursor.fetchall()]
        
        for job in jobs:
            job_id = job['id']
            
            # Calculate state with pending capture awareness
            pending = parse_iso(job['next_scheduled_capture_at']) if job.get('next_scheduled_capture_at') else None
            status, next_capture, reason = calculate_job_state(job, now, pending)
            
            if status == 'active' and next_capture:
                self.scheduled_captures[job_id] = next_capture
                logger.debug(f"Loaded scheduled capture for job {job_id}: {to_iso(next_capture)}")
        
        logger.info(f"Hydrated {len(self.scheduled_captures)} scheduled captures from database")
    
    def _update_job_status(self, job: dict, now: datetime) -> None:
        """
        Update job status based on current conditions.
        Uses context-aware calculator that understands pending captures.
        """
        job_id = job['id']
        current_status = job['status']
        
        # Get pending capture if one exists
        pending = parse_iso(job['next_scheduled_capture_at']) if job.get('next_scheduled_capture_at') else None
        
        # Calculate correct state with full context
        # Important: passing pending ensures we don't recalculate next capture if one is already scheduled
        new_status, next_capture, reason = calculate_job_state(job, now, pending)
        
        # Update database if status changed OR if next_capture changed OR if we need to clear warning for sleeping jobs
        next_capture_iso = to_iso(next_capture) if next_capture else None
        current_next_capture_iso = job.get('next_scheduled_capture_at')
        has_warning = job.get('warning_message') is not None
        should_clear_warning = has_warning and new_status in ('sleeping', 'completed', 'disabled')
        
        if new_status != current_status or next_capture_iso != current_next_capture_iso or should_clear_warning:
            with get_db() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "UPDATE jobs SET status = ?, next_scheduled_capture_at = ?, warning_message = NULL, updated_at = ? WHERE id = ?",
                    (new_status, next_capture_iso, to_iso(now), job_id)
                )
            job['status'] = new_status
            job['next_scheduled_capture_at'] = next_capture_iso
            job['warning_message'] = None
            
            if new_status != current_status:
                logger.info(f"Job {job_id} ({job['name']}) status: {current_status} -> {new_status} - {reason}")
                # Send webhook on completion
                if new_status == 'completed' and current_status != 'completed':
                    send_webhook_event('completed', job['name'], job_id)
                    add_event(f"Job '{job['name']}' completed", "job", {"job_id": job_id})
            if next_capture_iso != current_next_capture_iso:
                logger.debug(f"Job {job_id} ({job['name']}) next_scheduled_capture_at updated: {current_next_capture_iso} -> {next_capture_iso}")
            if should_clear_warning:
                logger.debug(f"Job {job_id} ({job['name']}) cleared warning message in {new_status} state")
        
        # Update in-memory queue with the value from database
        db_next_capture = parse_iso(job['next_scheduled_capture_at']) if job.get('next_scheduled_capture_at') else None
        
        if new_status == 'active' and db_next_capture:
            self.scheduled_captures[job_id] = db_next_capture
        else:
            self.scheduled_captures.pop(job_id, None)
    
    def _check_and_capture(self):
        """Check scheduled jobs and capture if it's time, using parallel execution"""
        now = get_now()
        
        # Get all jobs that might need processing
        # Include jobs with pending captures even if past end_datetime
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM jobs
                WHERE status IN ('active', 'sleeping')
                AND datetime(start_datetime) <= datetime(?)
                AND (
                    end_datetime IS NULL 
                    OR datetime(end_datetime) >= datetime(?)
                    OR (
                        next_scheduled_capture_at IS NOT NULL
                        AND datetime(next_scheduled_capture_at) <= datetime(end_datetime)
                    )
                )
            """, (to_iso(now), to_iso(now)))
            
            jobs = [dict_from_row(row) for row in cursor.fetchall()]
        
        logger.debug(f"Check at {to_iso(now)}: Found {len(jobs)} active/sleeping jobs")
        
        # PHASE 1: Update job statuses (sleeping/active/completed)
        for job in jobs:
            self._update_job_status(job, now)

        # PHASE 1.5: Release in-progress markers whose worker never finished,
        # so a crashed capture cannot silently block a job until a restart.
        self._reclaim_stuck_captures()
        
        # Storage guard: pause capturing and auto-builds while the captures
        # volume is below the configured free-space minimum. The retention and
        # quota cleanups further down still run — they free space.
        storage_low = disk_is_low()
        if storage_low and not self.disk_low_notified:
            self.disk_low_notified = True
            from .disk_guard import free_bytes
            from .import_service import get_captures_path
            free_gb = (free_bytes(get_captures_path()) or 0) / (1024 ** 3)
            logger.warning(f"Storage space low ({free_gb:.1f} GB free) — capture paused")
            send_event('storage_low', 'Meteocam', 0, error_message=f"{free_gb:.1f} GB free")
            add_event(f"Storage space low ({free_gb:.1f} GB free) — capture paused", "system", {})
        elif not storage_low and self.disk_low_notified:
            self.disk_low_notified = False
            logger.info("Storage space recovered — capture resumed")
            add_event("Storage space recovered — capture resumed", "system", {})

        # PHASE 2: Collect jobs ready for capture
        jobs_to_capture = []
        for job in jobs:
            if storage_low:
                break
            # Skip if not active after update
            if job['status'] != 'active':
                continue
            
            job_id = job['id']
            scheduled_time = self.scheduled_captures.get(job_id)
            
            # Check if capture time has arrived
            if not scheduled_time or now < scheduled_time:
                continue
            
            # Validate this capture should execute
            should_execute, reason = should_execute_capture(job, scheduled_time, now)
            if not should_execute:
                logger.debug(f"Job {job_id} ({job['name']}): Skipping capture - {reason}")
                continue
            
            # Only capture if not already in progress
            if not self.is_capture_in_progress(job_id):
                jobs_to_capture.append(job)
                self._mark_capture_started(job)
                logger.debug(f"Job {job_id} ({job['name']}) ready for capture (scheduled: {to_iso(scheduled_time)})")
            else:
                logger.debug(f"Job {job_id} ({job['name']}): Skipped capture (already in progress)")
        
        # PHASE 3: Execute captures in parallel
        if jobs_to_capture:
            self._execute_captures_parallel(jobs_to_capture, now)

        # PHASE 3.5: Alert on active jobs that went quiet. Captures run in the
        # background now, so a successful one re-arms its alert when it
        # finishes rather than before this pass.
        try:
            self._check_stale_captures(now)
        except Exception as e:
            logger.error(f"Error checking stale captures: {e}", exc_info=True)
        
        # PHASE 4: Check auto-builds (runs in its own daemon threads)
        if not storage_low:
            try:
                check_auto_builds()
            except Exception as e:
                logger.error(f"Error checking auto-builds: {e}", exc_info=True)

        # PHASE 5: Apply snapshot retention (throttled to once per day internally)
        try:
            check_retention()
        except Exception as e:
            logger.error(f"Error applying snapshot retention: {e}", exc_info=True)

        # PHASE 6: Per-job storage quotas (trim oldest snapshots when over);
        # always runs — this is what makes room when the disk is nearly full
        try:
            self._enforce_quotas(now)
        except Exception as e:
            logger.error(f"Error enforcing storage quotas: {e}", exc_info=True)

    def _enforce_quotas(self, now: datetime) -> None:
        """Delete oldest snapshots from jobs that exceed their storage quota."""
        from .retention import purge_job_to_quota

        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM jobs WHERE COALESCE(storage_quota_mb, 0) > 0")
            jobs = [dict_from_row(row) for row in cursor.fetchall()]

        for job in jobs:
            quota_bytes = (job.get('storage_quota_mb') or 0) * 1024 * 1024
            if (job.get('storage_size') or 0) <= quota_bytes:
                continue
            try:
                result = purge_job_to_quota(job, now)
            except Exception as e:
                logger.error(f"Quota purge failed for job {job.get('id')}: {e}", exc_info=True)
                continue
            if result['deleted']:
                send_event('quota_cleanup', job['name'], job['id'],
                           detail=f"{result['deleted']} snapshot(s)")
                add_event(
                    f"Storage quota: deleted {result['deleted']} snapshot(s) "
                    f"from '{job['name']}'",
                    "job",
                    {"job_id": job['id'], "deleted": result['deleted'],
                     "storage_quota_mb": job.get('storage_quota_mb')},
                )
    
    def _check_stale_captures(self, now: datetime) -> None:
        """Notify once when an active job stops producing snapshots.

        A job is 'stale' when its configured stale window (per-job minutes)
        has passed since its newest snapshot while the scheduler still
        considers it active — i.e. it should be capturing but isn't (camera
        offline, stream hung, ...). Alerts fire once per stale episode; the
        next successful capture re-arms them.
        """
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT j.id, j.name, j.stale_alert_minutes,
                       COALESCE(
                           (SELECT MAX(c.captured_at) FROM captures c WHERE c.job_id = j.id),
                           j.start_datetime
                       ) AS last_capture
                FROM jobs j
                WHERE j.status = 'active'
                  AND COALESCE(j.stale_alert_minutes, 0) > 0
            """)
            rows = cursor.fetchall()

        for row in rows:
            job_id, job_name, minutes, last_capture = row[0], row[1], row[2], row[3]
            if job_id in self.stale_notified:
                continue
            try:
                last_dt = parse_iso(last_capture) if last_capture else None
            except Exception:
                continue
            if last_dt is None:
                continue

            age_minutes = (now - last_dt).total_seconds() / 60.0
            if age_minutes < minutes:
                continue

            self.stale_notified.add(job_id)
            in_progress = self.is_capture_in_progress(job_id)
            suffix = " (a capture attempt is still marked in progress)" if in_progress else ""
            logger.warning(
                f"Job {job_id} ({job_name}): no new snapshot for "
                f"{age_minutes:.0f} min (threshold {minutes} min){suffix}"
            )
            send_event('stale_capture', job_name, job_id,
                       error_message=f"{age_minutes:.0f} minutes")
            add_event(
                f"Stale capture: no new snapshot from '{job_name}' for "
                f"{age_minutes:.0f} minutes{suffix}",
                "job", {"job_id": job_id, "stale_minutes": minutes,
                        "in_progress": in_progress},
            )

    def _execute_captures_parallel(self, jobs: list, capture_time: datetime):
        """Submit captures to the worker pool without blocking the loop.

        The scheduler used to wait here for every submitted capture. That made
        the whole schedule hostage to the slowest source (an RTSP camera that
        needed the full FFMPEG_TIMEOUT, a YouTube resolve, ...): other jobs'
        captures were delayed by every slow capture, and a capture that never
        returned also stopped the loop from ever reaping it. Each worker
        finalizes its own schedule state and `captures_in_progress` keeps a
        second capture for the same job from starting meanwhile.
        """
        if not jobs:
            return
        logger.debug(f"Executing {len(jobs)} capture(s) in parallel")

        for job in jobs:
            try:
                future = self.executor.submit(self._execute_single_capture, job, capture_time)
            except Exception as e:
                # Submission failed (pool shutting down / out of resources):
                # don't leave the job marked in progress forever.
                self._mark_capture_finished(job['id'])
                logger.error(f"Could not schedule capture for job {job['id']}: {e}", exc_info=True)
                continue
            future.add_done_callback(
                lambda fut, job=job: self._log_capture_task_failure(fut, job)
            )

    @staticmethod
    def _log_capture_task_failure(future, job: dict):
        """Surface an exception that escaped a capture task."""
        try:
            future.result()
        except Exception as e:
            logger.error(f"Capture task failed for job {job['id']}: {e}", exc_info=True)

    def _execute_single_capture(self, job: dict, capture_time: datetime):
        """Execute a single capture and update the schedule"""
        job_id = job['id']
        threshold = job.get('warning_threshold', 3) or 3
        was_in_warning = False
        captured = False  # set by capture_image(); False for an unchanged static image
        
        try:
            logger.debug(f"Attempting capture for job {job_id}: {job['name']}")
            success, error_message, captured = capture_image(job)
            
            if success:
                prev_failures = self.failure_counts.get(job_id, 0)
                self.failure_counts[job_id] = 0
                if captured:
                    self.stale_notified.discard(job_id)  # re-arm the stale alert
                    logger.debug(f"Successfully captured image for job {job_id}: {job['name']}")
                else:
                    logger.debug(f"Static image unchanged for job {job_id}: {job['name']}")
                was_in_warning = prev_failures >= threshold
            else:
                self.failure_counts[job_id] = self.failure_counts.get(job_id, 0) + 1
                consecutive_failures = self.failure_counts[job_id]
                
                logger.warning(f"Capture failed for job {job_id}: {job['name']} - {error_message} (failure {consecutive_failures}/{threshold})")
                
                if consecutive_failures >= threshold:
                    with get_db() as conn:
                        cursor = conn.cursor()
                        cursor.execute(
                            "UPDATE jobs SET warning_message = ? WHERE id = ?",
                            (f"{error_message} (after {consecutive_failures} consecutive failures)", job_id)
                        )
                    # Fire webhook when threshold is first reached
                    if consecutive_failures == threshold:
                        send_event('warning', job['name'], job_id, consecutive_failures, error_message)
                else:
                    with get_db() as conn:
                        cursor = conn.cursor()
                        cursor.execute(
                            "UPDATE jobs SET warning_message = NULL WHERE id = ?",
                            (job_id,)
                        )
        except Exception as e:
            logger.error(f"Failed to capture for job {job_id}: {e}", exc_info=True)
            
            self.failure_counts[job_id] = self.failure_counts.get(job_id, 0) + 1
            consecutive_failures = self.failure_counts[job_id]
            
            if consecutive_failures >= threshold:
                with get_db() as conn:
                    cursor = conn.cursor()
                    cursor.execute(
                        "UPDATE jobs SET warning_message = ? WHERE id = ?",
                        (f"Exception during capture: {str(e)} (after {consecutive_failures} consecutive failures)", job_id)
                    )
                if consecutive_failures == threshold:
                    send_event('warning', job['name'], job_id, consecutive_failures, str(e))
        finally:
            # Finalizing the schedule must never keep the job out of the queue.
            # An exception here used to skip the `captures_in_progress` cleanup
            # below and silently freeze the job until a full restart.
            try:
                self._finalize_capture(job_id, job['name'], capture_time,
                                       captured, was_in_warning)
            except Exception as e:
                logger.error(
                    f"Failed to persist scheduling state for job {job_id} "
                    f"after a capture: {e}",
                    exc_info=True,
                )
            finally:
                self._mark_capture_finished(job_id)

    def _finalize_capture(self, job_id: int, job_name: str, capture_time: datetime,
                          captured: bool, was_in_warning: bool):
        """Record the capture outcome and schedule the job's next capture."""
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM jobs WHERE id = ?", (job_id,))
            row = cursor.fetchone()
            if not row:
                return
            job = dict_from_row(row)

            # Only advance last_captured_at when a snapshot was actually
            # written — an unchanged static image is not a new capture.
            if captured:
                cursor.execute(
                    "UPDATE jobs SET last_captured_at = ? WHERE id = ?",
                    (to_iso(capture_time), job_id)
                )
                job['last_captured_at'] = to_iso(capture_time)

            # Calculate next state (no pending capture now - we just captured)
            new_status, next_capture, reason = calculate_job_state(
                job, capture_time, pending_capture_time=None)

            # Update database
            cursor.execute(
                "UPDATE jobs SET status = ?, next_scheduled_capture_at = ?, updated_at = ? WHERE id = ?",
                (new_status, to_iso(next_capture) if next_capture else None, to_iso(capture_time), job_id)
            )

            # Send deferred notifications now that we know the final status
            if new_status == 'completed' and job.get('status') != 'completed':
                send_event('completed', job_name, job_id)
                add_event(f"Job '{job_name}' completed", "job", {"job_id": job_id})
                self.failure_counts.pop(job_id, None)
            elif was_in_warning:
                send_event('recovered', job_name, job_id)

            # Update in-memory queue
            if new_status == 'active' and next_capture:
                self.scheduled_captures[job_id] = next_capture
                logger.debug(f"Job {job_id} next capture at {to_iso(next_capture)}")
            else:
                self.scheduled_captures.pop(job_id, None)
                logger.info(f"Job {job_id} status: {new_status}")


# Singleton instance
_scheduler_instance = None

def get_scheduler() -> CaptureScheduler:
    """Get the singleton scheduler instance"""
    global _scheduler_instance
    if _scheduler_instance is None:
        _scheduler_instance = CaptureScheduler()
    return _scheduler_instance
