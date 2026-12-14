"""
Auto-build service — automatically generates timelapse videos on a schedule
"""
import os
import queue
import re
import logging
import threading
from datetime import datetime, timedelta
from typing import Optional

from ..database import get_db, dict_from_row
from ..utils import get_now, to_iso, parse_iso
from .video_processor import process_video
from .event_service import add_event
from .job_state import parse_time_string
from .notifications import send_event
from .text_overlay import job_overlay_config, overlay_target

logger = logging.getLogger(__name__)

# Auto-builds are rendered one at a time. Each due job is queued together with
# the capture window that was computed when it became due: waiting behind other
# renders must never move that window forward, otherwise a midnight build that
# starts at 03:00 because of a backlog would silently skip a day of snapshots.
_build_queue: "queue.Queue[Optional[dict]]" = queue.Queue()
_worker_lock = threading.Lock()
_worker_thread: Optional[threading.Thread] = None


def reset_stuck_auto_builds():
    """Reset any auto_build_in_progress flags left by a previous crash/restart."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE jobs SET auto_build_in_progress = 0 WHERE auto_build_in_progress = 1")
        if cursor.rowcount > 0:
            logger.info(f"Reset {cursor.rowcount} stuck auto-build flag(s) from previous run")


def check_auto_builds():
    """Check all jobs for pending auto-builds and trigger if due."""
    now = get_now()

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM jobs
            WHERE auto_build_enabled = 1
              AND auto_build_in_progress = 0
              AND status IN ('active', 'sleeping', 'completed')
              AND capture_count > 0
              AND last_auto_build_at IS NOT NULL
        """)
        jobs = [dict_from_row(row) for row in cursor.fetchall()]

    for job in jobs:
        if _is_auto_build_due(job, now):
            # Atomically claim the job to prevent race conditions
            with get_db() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "UPDATE jobs SET auto_build_in_progress = 1 WHERE id = ? AND auto_build_in_progress = 0",
                    (job['id'],)
                )
                if cursor.rowcount == 0:
                    continue  # Another thread already claimed it

            # Freeze the window at the moment the build became due. The queue
            # may delay the actual render; the selected snapshots must not move.
            try:
                start_time, end_time = _get_auto_build_window(job, now)
                _ensure_worker()
                _build_queue.put({
                    'job': job,
                    'now': now,
                    'window': (start_time, end_time),
                })
            except Exception as e:
                logger.error(
                    f"Could not queue auto-build for job {job['id']}: {e}",
                    exc_info=True,
                )
                with get_db() as conn:
                    conn.execute(
                        "UPDATE jobs SET auto_build_in_progress = 0 WHERE id = ?",
                        (job['id'],)
                    )


def _ensure_worker() -> None:
    """Start the single serial auto-build worker if it is not running."""
    global _worker_thread
    with _worker_lock:
        if _worker_thread is not None and _worker_thread.is_alive():
            return
        _worker_thread = threading.Thread(
            target=_auto_build_worker,
            name="auto-build-worker",
            daemon=True,
        )
        _worker_thread.start()


def _auto_build_worker() -> None:
    """Render queued auto-builds sequentially, one completion at a time."""
    while True:
        request = _build_queue.get()
        try:
            if request is None:
                return
            _run_auto_build(
                request['job'],
                request['now'],
                window=request['window'],
            )
        except Exception as e:
            logger.error(f"Auto-build worker error: {e}", exc_info=True)
        finally:
            _build_queue.task_done()


def _is_auto_build_due(job: dict, now: datetime) -> bool:
    """Determine if a job's auto-build is due.

    Two modes:
    - Time-of-day (auto_build_time set): builds once per local calendar day,
      at the configured wall-clock time. The "once per day" guard compares the
      local date of the last build, so a restart or a missed window never
      produces two builds on the same day.
    - Interval (fallback): builds every auto_build_interval_hours.
    """
    last_build = job.get('last_auto_build_at')
    if not last_build:
        return False

    last_build_dt = parse_iso(last_build)

    scheduled_time = job.get('auto_build_time')
    if scheduled_time:
        try:
            today_build = _daily_build_datetime(now, scheduled_time)
        except (ValueError, IndexError):
            # Corrupt value in the DB — fall back to interval mode rather than
            # letting one bad row break the whole auto-build pass.
            logger.warning(
                f"Job {job.get('id')}: invalid auto_build_time '{scheduled_time}', "
                f"falling back to the build interval"
            )
        else:
            # Already built on the current local day
            if last_build_dt.date() >= now.date():
                return False
            return now >= today_build

    interval = timedelta(hours=job.get('auto_build_interval_hours', 168))
    return now >= last_build_dt + interval


def _daily_build_datetime(reference: datetime, hhmm: str) -> datetime:
    """Combine a reference date with an HH:MM string, preserving the local tz.

    Uses datetime.combine (not timedelta arithmetic) so the result stays on the
    correct wall-clock time across DST transitions.
    """
    tzinfo = reference.tzinfo
    return datetime.combine(reference.date(), parse_time_string(hhmm), tzinfo=tzinfo)


def _get_auto_build_window(job: dict, now: datetime) -> tuple[str, str]:
    """Return the exact capture range for the next auto-build.

    Time-of-day builds are anchored to the schedule rather than to the moment
    the scheduler happened to start: a midnight job triggered at 00:00:07
    still renders the previous local schedule boundary up to today's boundary
    — not an arbitrary "last 24 hours and 7 seconds" window. Interval builds
    keep their (last build, now] range.
    """
    scheduled_time = job.get('auto_build_time')
    if scheduled_time:
        try:
            end = _daily_build_datetime(now, scheduled_time)
        except (ValueError, IndexError):
            logger.warning(
                f"Job {job.get('id')}: invalid auto_build_time '{scheduled_time}', "
                f"falling back to the build interval"
            )
        else:
            return to_iso(end - timedelta(days=1)), to_iso(end)

    last_build = job.get('last_auto_build_at')
    return last_build, to_iso(now)


def _capture_date_label(first_capture_at: str, last_capture_at: str) -> str:
    """Name a build after the local calendar day(s) of its actual captures.

    A single-day build uses YYYYMMDD. Builds spanning multiple days use an
    inclusive YYYYMMDD-YYYYMMDD range instead of favouring either day's frame
    count or using the render date.
    """
    first_date = parse_iso(first_capture_at).strftime("%Y%m%d")
    last_date = parse_iso(last_capture_at).strftime("%Y%m%d")
    return first_date if first_date == last_date else f"{first_date}-{last_date}"


def get_next_auto_build_at(job: dict) -> Optional[str]:
    """Calculate the next auto-build time for a job. Returns ISO string or None."""
    if not job.get('auto_build_enabled') or not job.get('last_auto_build_at'):
        return None

    last_build_dt = parse_iso(job['last_auto_build_at'])
    scheduled_time = job.get('auto_build_time')

    if scheduled_time:
        now = get_now()
        try:
            today_build = _daily_build_datetime(now, scheduled_time)
        except (ValueError, IndexError):
            logger.warning(f"Job {job.get('id')}: invalid auto_build_time '{scheduled_time}', falling back to interval")
        else:
            # Not yet built on the current local day: today if the time is still
            # ahead of us (or just passed and the build is pending), else tomorrow.
            if last_build_dt.date() < now.date():
                return to_iso(today_build)
            tomorrow = now.date() + timedelta(days=1)
            return to_iso(datetime.combine(tomorrow, parse_time_string(scheduled_time), tzinfo=now.tzinfo))

    interval = timedelta(hours=job.get('auto_build_interval_hours', 168))
    return to_iso(last_build_dt + interval)


def _run_auto_build(job: dict, now: datetime,
                    window: Optional[tuple[str, str]] = None):
    """Execute an auto-build for a job.

    The in_progress flag is already set before this function is called. When
    the build went through the queue, `window` carries the capture range that
    was fixed when the build became due, so render delays cannot shift it.
    """
    job_id = job['id']
    job_name = job['name']
    success = False
    end_time = to_iso(now)

    try:
        logger.info(f"Auto-build starting for job {job_id} ({job_name})")

        if window is not None:
            start_time, end_time = window
        else:
            start_time, end_time = _get_auto_build_window(job, now)

        # Use the same half-open range as process_video: captures exactly on
        # the start boundary belong to the previous build, not this one. Keep
        # the actual first/last capture dates for a render-time-independent name.
        with get_db() as conn:
            cursor = conn.cursor()
            if start_time:
                cursor.execute(
                    "SELECT COUNT(*), MIN(captured_at), MAX(captured_at) FROM captures "
                    "WHERE job_id = ? AND captured_at > ? AND captured_at <= ?",
                    (job_id, start_time, end_time)
                )
            else:
                cursor.execute(
                    "SELECT COUNT(*), MIN(captured_at), MAX(captured_at) FROM captures "
                    "WHERE job_id = ? AND captured_at <= ?",
                    (job_id, end_time)
                )
            count, first_capture_at, last_capture_at = cursor.fetchone()

        if count == 0:
            logger.info(f"Auto-build skipped for job {job_id} ({job_name}): no new captures")
            return

        # Optional: aim for a target video length instead of a fixed FPS.
        # fps = frames / target seconds, clamped to something encodable.
        framerate = int(job.get('auto_build_fps', 30) or 30)
        target_seconds = int(job.get('auto_build_target_seconds') or 0)
        if target_seconds > 0:
            framerate = max(1, min(240, round(count / target_seconds)))
            logger.info(
                f"Auto-build {job_id}: {count} frame(s) over {target_seconds}s "
                f"target -> {framerate} fps"
            )

        date_str = _capture_date_label(first_capture_at, last_capture_at)
        sanitized_name = re.sub(r'[^\w\s-]', '', job_name).strip()

        from .import_service import get_timelapses_path
        from ..helpers.file_helpers import make_relative
        videos_path = get_timelapses_path()
        job_folder = f"{job_id}_{sanitized_name}"

        # The job's overlay render target decides how this build treats text:
        # - 'timelapse' (default): burn the overlay during the build — one video
        # - 'snapshots': captures already contain the overlay — render as-is
        # - 'both': two videos — clean, and one from the overlay-baked twins
        overlay_cfg = job_overlay_config(dict(job))
        target = overlay_target(overlay_cfg) if overlay_cfg else None

        base_name = f"{sanitized_name}_auto_{date_str}"
        variants = [(base_name, False, overlay_cfg)]
        if overlay_cfg and target == 'both':
            variants = [
                (base_name, False, None),
                (f"{base_name}_overlay", True, None),
            ]
        elif overlay_cfg and target == 'snapshots':
            variants = [(base_name, False, None)]

        # Insert with placeholder path to get the video ID
        now_str = to_iso(now)
        video_ids = []
        for variant_name, use_snapshot_overlays, variant_overlay in variants:
            with get_db() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    INSERT INTO processed_videos (
                        job_id, job_name, name, file_path, file_size, resolution,
                        framerate, quality, start_time, end_time,
                        total_frames, duration_seconds, status, build_source, created_at
                    ) VALUES (?, ?, ?, '', 0, ?, ?, ?, ?, ?, 0, 0, 'processing', 'auto', ?)
                """, (
                    job_id, job_name, variant_name,
                    'native',
                    framerate,
                    job.get('auto_build_quality', 'medium'),
                    start_time,
                    end_time,
                    now_str
                ))
                video_id = cursor.lastrowid

                # Create folder: {job_id}_{job_name}/{video_id}_{video_name}/
                video_folder = f"{video_id}_{variant_name}"
                video_dir = os.path.join(videos_path, job_folder, video_folder)
                os.makedirs(video_dir, exist_ok=True)
                output_path = os.path.join(video_dir, f"{variant_name}.mp4")
                rel_output = make_relative(output_path, videos_path)
                cursor.execute(
                    "UPDATE processed_videos SET file_path = ? WHERE id = ?",
                    (rel_output, video_id)
                )
            video_ids.append(video_id)

            process_video(
                video_id=video_id,
                job_dict=dict(job),
                resolution='native',
                framerate=framerate,
                quality=job.get('auto_build_quality', 'medium'),
                start_capture_id=None,
                end_capture_id=None,
                start_time=start_time,
                end_time=end_time,
                start_time_exclusive=True,
                output_path=output_path,
                text_overlay=variant_overlay,
                use_snapshot_overlays=use_snapshot_overlays,
                encoder=job.get('auto_build_encoder', 'auto'),
            )

        with get_db() as conn:
            cursor = conn.cursor()
            placeholders = ','.join('?' for _ in video_ids)
            cursor.execute(
                f"SELECT id, status FROM processed_videos WHERE id IN ({placeholders})",
                video_ids
            )
            statuses = {row[0]: row[1] for row in cursor.fetchall()}

        failed_ids = [vid for vid in video_ids if statuses.get(vid) != 'completed']
        if not failed_ids:
            success = True
            logger.info(f"Auto-build completed for job {job_id} ({job_name}): video_ids={video_ids}")
            send_event('auto_build_complete', job_name, job_id)
            add_event(f"Auto-build completed for '{job_name}'", "video", {"job_id": job_id, "video_ids": video_ids})

            # Optional YouTube auto-upload. Only the primary variant is
            # uploaded (a 'both' overlay target also renders an overlay twin),
            # so one build yields one YouTube video.
            if job.get('youtube_upload_enabled') and video_ids:
                try:
                    from .youtube_upload import enqueue_upload, is_configured
                    if is_configured():
                        enqueue_upload(video_ids[0])
                    else:
                        logger.info(
                            f"Auto-build {job_id}: YouTube upload is enabled but OAuth "
                            f"credentials are not configured; skipping upload"
                        )
                except Exception as e:
                    logger.warning(f"Could not queue YouTube upload for auto-build {job_id}: {e}")
        else:
            logger.warning(f"Auto-build failed for job {job_id} ({job_name}): failed video_ids={failed_ids}")
            send_event('auto_build_failed', job_name, job_id)
            add_event(f"Auto-build failed for '{job_name}'", "video", {"job_id": job_id, "video_ids": failed_ids})

    except Exception as e:
        logger.error(f"Auto-build error for job {job_id} ({job_name}): {e}", exc_info=True)
    finally:
        # Always clear in_progress flag and advance timer to prevent rapid retries
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE jobs SET auto_build_in_progress = 0, last_auto_build_at = ? WHERE id = ?",
                (end_time, job_id)
            )
