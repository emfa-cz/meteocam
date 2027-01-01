"""
Video processing service - builds timelapse videos from captured images
"""
import subprocess
import os
import re
import selectors
import tempfile
import threading
from typing import Dict, Any, Optional, Tuple
import logging

from .. import config
from ..database import get_db
from .event_service import add_event

logger = logging.getLogger(__name__)

# Track active ffmpeg processes by video_id for cancellation
_active_processes: Dict[int, subprocess.Popen] = {}
_process_lock = threading.Lock()


def register_active_process(video_id: int, process: subprocess.Popen) -> None:
    """Register a running ffmpeg process so cancel_video() can stop it."""
    with _process_lock:
        _active_processes[video_id] = process


def unregister_active_process(video_id: int) -> None:
    """Remove a finished process from the cancellation registry."""
    with _process_lock:
        _active_processes.pop(video_id, None)


def _ffmpeg_concat_escape(path: str) -> str:
    """Escape a path for safe use inside an ffmpeg concat demuxer file entry
    (`file '...'`). The concat demuxer treats a single-quoted value like a
    POSIX shell single-quoted string — an embedded literal quote must be
    written as close-quote, escaped-quote, reopen-quote (`'\\''`), otherwise
    ffmpeg silently truncates the path at the first embedded quote and fails
    to find the file. Verified against real ffmpeg behavior."""
    return path.replace("'", "'\\''")


_RESOLUTION_RE = re.compile(r'^\d+x\d+$')

# An output shorter than this fraction of the concat list's nominal duration is
# treated as a truncated build, not a success. ffmpeg exits 0 when the concat
# demuxer cannot open an input file, leaving a video that just stops at that
# point; the exit code alone must not be trusted.
TRUNCATION_TOLERANCE = 0.9


def _is_usable_frame(path: str) -> bool:
    """True when a capture file exists and is not empty.

    Only a cheap filesystem check: decoding every frame before the build would
    double the work. Corrupt-but-present files are caught by the post-build
    duration check instead.
    """
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


def _probe_video_duration(video_path: str) -> Optional[float]:
    """Duration of a video in seconds via ffprobe, or None when unavailable."""
    try:
        result = subprocess.run(
            [
                'ffprobe', '-v', 'error',
                '-show_entries', 'format=duration',
                '-of', 'csv=p=0',
                video_path,
            ],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode == 0 and result.stdout.strip():
            return float(result.stdout.strip())
    except Exception:
        pass
    return None


def _detect_truncated_output(output_path: str, expected_frames: int,
                             framerate: int, last_frame_count: int) -> Optional[str]:
    """Error message when ffmpeg produced far less video than the list asked for.

    Prefers ffprobe's duration, falling back to the last progress frame count.
    Returns None when the output looks complete or cannot be verified.
    """
    if expected_frames <= 0 or framerate <= 0:
        return None

    expected_duration = expected_frames / framerate
    probed = _probe_video_duration(output_path)
    if probed is not None:
        observed = probed
    elif last_frame_count:
        observed = last_frame_count / framerate
    else:
        return None

    if observed >= expected_duration * TRUNCATION_TOLERANCE:
        return None

    return (
        f"FFMPEG output is truncated: expected about {expected_duration:.1f}s "
        f"({expected_frames} frames at {framerate} fps), got {observed:.1f}s. "
        "At least one snapshot file could not be read."
    )


def _scale_filter(resolution: Optional[str]) -> Optional[str]:
    """Build the ffmpeg `-vf` value for the requested output size.

    'native' (and empty) means no filter at all: the video keeps the frames'
    own dimensions. A concrete WxH fits the frames inside that box while
    preserving the aspect ratio (never stretching), with a second pass that
    forces even dimensions for yuv420p/x264.

    Raises ValueError for a malformed size.
    """
    if not resolution or resolution == 'native':
        return None
    if not _RESOLUTION_RE.match(resolution):
        raise ValueError(f"Invalid resolution format: {resolution}")
    width, height = resolution.split('x')
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    )


def _probe_image_size(file_path: str) -> Optional[Tuple[int, int]]:
    """(width, height) of a capture image, or None when it can't be read."""
    try:
        from PIL import Image
        from ..helpers.file_helpers import resolve_capture_path
        with Image.open(resolve_capture_path(file_path)) as img:
            return img.width, img.height
    except Exception:
        return None


def process_video(
    video_id: int,
    job_dict: Dict[str, Any],
    resolution: str,
    framerate: int,
    quality: str,
    start_capture_id: Optional[int],
    end_capture_id: Optional[int],
    start_time: Optional[str],
    end_time: Optional[str],
    output_path: str,
    text_overlay: Optional[Dict[str, Any]] = None,
    use_snapshot_overlays: bool = False,
    encoder: Optional[str] = None,
    start_time_exclusive: bool = False
):
    """
    Process a timelapse video from captured images
    
    Args:
        video_id: ID of the video record in database
        job_dict: Job configuration
        resolution: Output resolution ("native" keeps the frames' own size; a
            WxH string fits the video inside that box without distorting)
        framerate: Output framerate
        quality: Quality setting (low, medium, high, maximum)
        start_capture_id: First capture to include (optional, for backward compatibility)
        end_capture_id: Last capture to include (optional, for backward compatibility)
        start_time: Start timestamp for captures (optional)
        end_time: End timestamp for captures (optional)
        output_path: Path to save the output video
        use_snapshot_overlays: Build from the overlay-baked twins of the
            captures (falling back to the clean file where no twin exists)
            instead of applying `text_overlay` during this build.
        encoder: ffmpeg encoder to use ('auto' picks the best available
            hardware encoder, falling back to software x264).
        start_time_exclusive: Treat start_time as an open lower bound. Scheduled
            builds use this so a capture exactly on a schedule boundary belongs
            to exactly one video (the previous one).
    """
    try:
        logger.info(f"Starting video processing for video_id={video_id}")
        logger.info(f"Time range: start_time={start_time}, end_time={end_time}")
        logger.info(f"ID range: start_capture_id={start_capture_id}, end_capture_id={end_capture_id}")
        
        # Get captures for this job
        with get_db() as conn:
            cursor = conn.cursor()
            
            query = "SELECT * FROM captures WHERE job_id = ?"
            params = [job_dict['id']]
            
            # Prefer time-based filtering over ID-based filtering
            if start_time:
                query += " AND captured_at > ?" if start_time_exclusive else " AND captured_at >= ?"
                params.append(start_time)
            elif start_capture_id:
                query += " AND id >= ?"
                params.append(start_capture_id)
            
            if end_time:
                query += " AND captured_at <= ?"
                params.append(end_time)
            elif end_capture_id:
                query += " AND id <= ?"
                params.append(end_capture_id)
            
            query += " ORDER BY captured_at ASC"
            
            logger.info(f"Query: {query}")
            logger.info(f"Params: {params}")
            
            cursor.execute(query, params)
            captures = cursor.fetchall()
        
        if not captures:
            _update_video_status(video_id, 'failed', 0, "No captures found for processing")
            return
        
        total_frames = len(captures)
        logger.info(f"Processing {total_frames} frames")
        
        # Get first and last capture timestamps
        first_capture_time = captures[0][4]  # captured_at from first capture
        last_capture_time = captures[-1][4]  # captured_at from last capture
        
        # Update video with actual capture range
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE processed_videos
                SET start_time = ?, end_time = ?
                WHERE id = ?
            """, (first_capture_time, last_capture_time, video_id))
        
        # Create a temporary file list for ffmpeg
        import tempfile
        
        overlay_dir = None
        # Snapshot overlays are already burned into the files on disk, so this
        # build only has to pick the right file per capture — never re-render.
        from .text_overlay import config_is_active
        use_overlay = not use_snapshot_overlays and config_is_active(text_overlay)

        if use_overlay:
            # Process frames with text overlay using PIL
            from .text_overlay import process_frames_with_overlay
            overlay_dir = tempfile.mkdtemp(prefix='overlay_')
            logger.info(f"Applying text overlay to {total_frames} frames...")
            
            def overlay_progress(frame_num, total):
                progress = (frame_num / total) * 40  # Overlay is ~40% of work
                _update_progress(video_id, progress)
            
            overlay_paths = process_frames_with_overlay(
                captures=captures,
                config=text_overlay,
                job_name=job_dict.get('name', ''),
                temp_dir=overlay_dir,
                total_frames=total_frames,
                progress_callback=overlay_progress,
                job=job_dict,
            )
            
            if not overlay_paths:
                _update_video_status(video_id, 'failed', 0, "Text overlay processing produced no frames")
                return
            
            logger.info(f"Text overlay applied to {len(overlay_paths)} frames")
        
        # Resolve every input path before handing the list to ffmpeg. The
        # concat demuxer stops silently at the first entry it cannot open (and
        # still exits 0), which used to truncate a whole timelapse at a single
        # missing file. Drop such frames here with a warning and build the
        # rest of the range instead.
        from ..helpers.file_helpers import resolve_capture_path, overlay_companion_path

        if use_overlay:
            candidate_paths = list(overlay_paths)
        else:
            candidate_paths = []
            for capture in captures:
                abs_fp = resolve_capture_path(capture[2])  # capture[2] is file_path
                if use_snapshot_overlays:
                    # Prefer the overlay-baked twin; fall back to the clean
                    # capture (e.g. frames captured before the job switched
                    # to a snapshot-overlay target).
                    twin = overlay_companion_path(abs_fp)
                    if os.path.exists(twin):
                        abs_fp = twin
                candidate_paths.append(abs_fp)

        frame_paths = []
        missing_paths = []
        for path in candidate_paths:
            if _is_usable_frame(path):
                frame_paths.append(path)
            else:
                missing_paths.append(path)

        if not frame_paths:
            _update_video_status(
                video_id, 'failed', 0,
                f"No readable capture files ({len(missing_paths)} missing or empty)"
            )
            return

        if missing_paths:
            logger.warning(
                f"Video {video_id}: skipping {len(missing_paths)} of "
                f"{len(candidate_paths)} missing/empty capture file(s) "
                f"(first: {missing_paths[0]})"
            )
            add_event(
                f"Video build (ID: {video_id}) skipped {len(missing_paths)} missing snapshot file(s)",
                "video",
                {
                    "video_id": video_id,
                    "missing": len(missing_paths),
                    "expected": len(candidate_paths),
                },
            )

        # Progress and the recorded duration describe the frames actually
        # built, not rows whose files have disappeared.
        total_frames = len(frame_paths)
        expected_frames = len(frame_paths)

        # 'native' output: probe the first usable frame so the video record
        # reports its real dimensions instead of the placeholder value.
        if not resolution or resolution == 'native':
            size = _probe_image_size(frame_paths[0])
            if size:
                with get_db() as conn:
                    conn.execute(
                        "UPDATE processed_videos SET resolution = ? WHERE id = ?",
                        (f"{size[0]}x{size[1]}", video_id),
                    )

        with tempfile.NamedTemporaryFile(mode='w', suffix='.txt', delete=False) as f:
            list_file = f.name
            for path in frame_paths:
                f.write(f"file '{_ffmpeg_concat_escape(path)}'\n")
                f.write(f"duration {1/framerate}\n")
        
        try:
            # Ensure output directory exists
            os.makedirs(os.path.dirname(output_path), exist_ok=True)

            # Resolve the encoder: 'auto' picks the best working hardware
            # encoder (NVENC/QSV/VAAPI/V4L2), otherwise software x264.
            from . import encoders as encoders_module
            encoder_id = encoders_module.resolve(encoder)
            with get_db() as conn:
                conn.execute(
                    "UPDATE processed_videos SET encoder = ? WHERE id = ?",
                    (encoder_id, video_id),
                )
            logger.info(f"Video {video_id}: using encoder {encoder_id} (requested: {encoder or 'auto'})")

            # Build ffmpeg command
            cmd = [
                'ffmpeg',
                '-loglevel', 'info',
            ]
            cmd += encoders_module.extra_input_args(encoder_id)
            cmd += [
                '-f', 'concat',
                '-safe', '0',
                '-i', list_file,
            ]
            scale_filter = _scale_filter(resolution)
            scale_filter = encoders_module.append_video_filters(encoder_id, scale_filter)
            if scale_filter:
                cmd += ['-vf', scale_filter]
            cmd += ['-r', str(framerate)]
            cmd += encoders_module.codec_args(encoder_id, quality)
            if encoders_module.needs_pixel_format(encoder_id):
                cmd += ['-pix_fmt', 'yuv420p']
            cmd += [
                '-y',
                output_path
            ]
            
            logger.info(f"Running ffmpeg command: {' '.join(cmd)}")
            
            # Run ffmpeg with progress tracking
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True
            )
            
            with _process_lock:
                _active_processes[video_id] = process
            
            try:
                # Monitor progress, collecting stderr for error reporting.
                # Wait on the stderr fd with a timeout (instead of a plain
                # blocking readline()) so a hung ffmpeg process -- one that
                # produces no output at all for VIDEO_BUILD_STALL_TIMEOUT
                # seconds, e.g. deadlocked on a corrupted frame -- is
                # detected and killed instead of blocking this worker
                # thread (and its BackgroundTasks thread-pool slot) forever.
                stderr_lines = []
                last_frame_count = 0
                stalled = False
                sel = selectors.DefaultSelector()
                sel.register(process.stderr, selectors.EVENT_READ)
                try:
                    while True:
                        if not sel.select(timeout=config.VIDEO_BUILD_STALL_TIMEOUT):
                            stalled = True
                            logger.error(
                                f"Video build stalled (no ffmpeg output for "
                                f"{config.VIDEO_BUILD_STALL_TIMEOUT}s), killing: video_id={video_id}"
                            )
                            process.kill()
                            break

                        line = process.stderr.readline()
                        if not line:
                            break
                        stderr_lines.append(line)

                        # Parse progress from ffmpeg output
                        if 'frame=' in line:
                            try:
                                frame_str = line.split('frame=')[1].split()[0]
                                current_frame = int(frame_str)
                                last_frame_count = max(last_frame_count, current_frame)
                                if use_overlay:
                                    # Overlay used 40%, encoding uses remaining 60%
                                    progress = 40 + (current_frame / total_frames) * 60
                                else:
                                    progress = (current_frame / total_frames) * 100
                                _update_progress(video_id, progress)
                            except (ValueError, IndexError):
                                pass
                finally:
                    sel.close()

                process.wait()
            finally:
                with _process_lock:
                    _active_processes.pop(video_id, None)

            if stalled:
                _update_video_status(
                    video_id, 'failed', 0,
                    f"FFMPEG build stalled (no output for over {config.VIDEO_BUILD_STALL_TIMEOUT}s) "
                    "and was terminated"
                )
                return

            if process.returncode == 0 and os.path.exists(output_path):
                file_size = os.path.getsize(output_path)
                duration = total_frames / framerate

                # ffmpeg exits 0 even when the concat demuxer aborts on an
                # unreadable input, leaving a video that just stops there.
                # Compare the produced duration with the requested frame
                # count instead of trusting the exit code alone.
                truncation_error = _detect_truncated_output(
                    output_path, expected_frames, framerate, last_frame_count
                )
                if truncation_error:
                    logger.error(f"Video processing failed: {truncation_error}")
                    try:
                        os.remove(output_path)
                    except OSError as e:
                        logger.warning(
                            f"Could not remove truncated output {output_path}: {e}"
                        )
                    _update_video_status(video_id, 'failed', 0, truncation_error)
                    return
                
                _update_video_completed(
                    video_id=video_id,
                    file_size=file_size,
                    total_frames=total_frames,
                    duration_seconds=duration
                )
                
                logger.info(f"Video processing completed: {output_path}")
            elif process.returncode in (-9, -15):
                # Killed by cancel_video — record already deleted, just clean up temp files
                logger.info(f"Video processing cancelled for video_id={video_id}")
                return
            else:
                error_msg = ''.join(stderr_lines[-20:]) if stderr_lines else "Unknown error"
                _update_video_status(video_id, 'failed', 0, f"FFMPEG error: {error_msg[:200]}")
                logger.error(f"Video processing failed: {error_msg[:500]}")
        
        finally:
            # Clean up temp files
            if os.path.exists(list_file):
                os.remove(list_file)
            if overlay_dir and os.path.isdir(overlay_dir):
                import shutil
                shutil.rmtree(overlay_dir, ignore_errors=True)
    
    except Exception as e:
        logger.error(f"Error processing video {video_id}: {e}")
        _update_video_status(video_id, 'failed', 0, str(e))


def _update_progress(video_id: int, progress: float):
    """Update video processing progress"""
    from .state_manager import update_video_state
    update_video_state(video_id, 'processing', min(progress, 100.0))


def cancel_video(video_id: int) -> bool:
    """Cancel an in-progress video build. Kills the process, removes files and DB record."""
    from ..helpers.file_helpers import resolve_video_path, delete_video_files, cleanup_empty_parents
    
    with _process_lock:
        process = _active_processes.get(video_id)
    if process and process.poll() is None:
        process.kill()
        process.wait()
        
        # Fetch record details before deleting
        video_name = None
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT name, file_path, thumbnail_path FROM processed_videos WHERE id = ?",
                (video_id,)
            )
            row = cursor.fetchone()
            if row:
                video_name = row['name'] or row[0]
                file_path = row['file_path'] or row[1]
                thumb_path = row['thumbnail_path'] or row[2] if len(row) > 2 else None
                # Delete partial output and thumbnail
                abs_fp = resolve_video_path(file_path) if file_path else None
                abs_thumb = resolve_video_path(thumb_path) if thumb_path else None
                delete_video_files(abs_fp, abs_thumb)
                # Clean up empty parent folders
                if abs_fp:
                    from .import_service import get_timelapses_path
                    cleanup_empty_parents(abs_fp, get_timelapses_path())
                # Remove DB record
                cursor.execute("DELETE FROM processed_videos WHERE id = ?", (video_id,))
        
        add_event(
            f"Video build cancelled: '{video_name or f'ID {video_id}'}'",
            "video",
            {"video_id": video_id}
        )
        logger.info(f"Video build cancelled and cleaned up: video_id={video_id}")
        
        with _process_lock:
            _active_processes.pop(video_id, None)
        return True
    return False


def _update_video_status(video_id: int, status: str, progress: float, message: str = ""):
    """Update video status"""
    from .state_manager import update_video_state
    update_video_state(video_id, status, progress, message)
    logger.info(f"Video {video_id} status: {status} - {message}")
    if status == 'failed':
        add_event(f"Video build failed (ID: {video_id})", "video", {"video_id": video_id, "error": message[:100]})
        # Manual builds notify here; auto-build failures are reported by the
        # auto-builder with its own event.
        try:
            with get_db() as conn:
                row = conn.execute(
                    "SELECT name, job_name, job_id, build_source FROM processed_videos WHERE id = ?",
                    (video_id,)
                ).fetchone()
            if row and (row[3] or 'manual') != 'auto':
                from .notifications import send_event
                send_event('video_build_failed', row[1] or row[0], row[2],
                           error_message=message)
        except Exception as e:
            logger.debug(f"Could not notify about failed build: {e}")


def _update_video_completed(video_id: int, file_size: int, total_frames: int, duration_seconds: float):
    """Mark video as completed with final metadata"""
    from .state_manager import update_video_state
    from ..helpers.file_helpers import resolve_video_path

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT name, file_path, job_name, job_id, build_source FROM processed_videos WHERE id = ?",
            (video_id,)
        )
        row = cursor.fetchone()
        video_name, video_path = row[0], resolve_video_path(row[1])
        job_name, job_id, build_source = row[2], row[3], row[4]

    update_video_state(
        video_id,
        'completed',
        progress=100,
        file_size=file_size,
        total_frames=total_frames,
        duration_seconds=duration_seconds
    )
    
    # Generate thumbnail after completion
    generate_thumbnail(video_id, video_path)
    
    logger.info(f"Completed video '{video_name}' (ID: {video_id}) - Frames: {total_frames}, Duration: {duration_seconds:.2f}s, Size: {file_size / (1024*1024):.2f}MB")
    add_event(f"Video '{video_name}' build completed", "video", {"video_id": video_id})

    # Manual builds notify here; auto-build completion is reported by the
    # auto-builder itself (which knows whether *all* variants succeeded).
    if (build_source or 'manual') != 'auto':
        try:
            from .notifications import send_event
            send_event('video_build_completed', job_name or video_name, job_id,
                       detail=f"\u201c{video_name}\u201d")
        except Exception as e:
            logger.debug(f"Could not notify about completed build: {e}")


def generate_thumbnail(video_id: int, video_path: str):
    """Extract a thumbnail frame from a completed video.
    video_path must be an absolute filesystem path."""
    if not os.path.exists(video_path):
        logger.warning(f"Cannot generate thumbnail: video file not found at {video_path}")
        return
    
    thumb_path = os.path.splitext(video_path)[0] + "_thumb.jpg"
    
    try:
        cmd = [
            'ffmpeg', '-loglevel', 'error',
            '-i', video_path,
            '-frames:v', '1',
            '-q:v', '2',
            '-y', thumb_path
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        
        if result.returncode == 0 and os.path.exists(thumb_path):
            from ..helpers.file_helpers import make_relative
            from .import_service import get_timelapses_path
            rel_thumb = make_relative(thumb_path, get_timelapses_path())
            with get_db() as conn:
                conn.execute(
                    "UPDATE processed_videos SET thumbnail_path = ? WHERE id = ?",
                    (rel_thumb, video_id)
                )
            logger.info(f"Generated thumbnail for video {video_id}: {thumb_path}")
        else:
            logger.warning(f"Thumbnail generation failed for video {video_id}: {result.stderr[:200]}")
    except Exception as e:
        logger.warning(f"Thumbnail generation error for video {video_id}: {e}")


def backfill_thumbnails():
    """Generate missing thumbnails for existing completed videos"""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, file_path FROM processed_videos
            WHERE status = 'completed' AND (thumbnail_path IS NULL OR thumbnail_path = '')
        """)
        rows = cursor.fetchall()
    
    if not rows:
        return
    
    logger.info(f"Backfilling thumbnails for {len(rows)} videos")
    from ..helpers.file_helpers import resolve_video_path
    for row in rows:
        generate_thumbnail(row[0], resolve_video_path(row[1]))


def _probe_video_width(video_path: str) -> Optional[int]:
    """Get the width of a video file using ffprobe."""
    try:
        cmd = [
            'ffprobe', '-v', 'error',
            '-select_streams', 'v:0',
            '-show_entries', 'stream=width',
            '-of', 'csv=p=0',
            video_path
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        if result.returncode == 0 and result.stdout.strip():
            return int(result.stdout.strip())
    except Exception:
        pass
    return None


def generate_gif(video_path: str, loop: bool = True, fps: int = 10) -> str:
    """Convert a video to an optimized GIF using two-pass palette method.
    Width is min(720, half the source resolution).
    Returns the path to the generated GIF file (caller must clean up)."""
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"Video file not found: {video_path}")

    source_width = _probe_video_width(video_path)
    if source_width:
        width = min(720, source_width // 2)
    else:
        width = 720

    tmp_dir = tempfile.mkdtemp(prefix="meteocam_gif_")
    palette_path = os.path.join(tmp_dir, "palette.png")
    gif_path = os.path.join(tmp_dir, "output.gif")

    vf_scale = f"fps={fps},scale={width}:-1:flags=lanczos"

    try:
        # Pass 1: generate optimized 128-color palette
        cmd_palette = [
            'ffmpeg', '-loglevel', 'error',
            '-i', video_path,
            '-vf', f'{vf_scale},palettegen=max_colors=128:stats_mode=diff',
            '-y', palette_path
        ]
        result = subprocess.run(cmd_palette, capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            raise RuntimeError(f"Palette generation failed: {result.stderr[:300]}")

        # Pass 2: create GIF using palette
        loop_flag = '0' if loop else '-1'
        cmd_gif = [
            'ffmpeg', '-loglevel', 'error',
            '-i', video_path,
            '-i', palette_path,
            '-filter_complex', f'[0:v]{vf_scale}[v];[v][1:v]paletteuse=dither=sierra2_4a',
            '-loop', loop_flag,
            '-y', gif_path
        ]
        result = subprocess.run(cmd_gif, capture_output=True, text=True, timeout=300)
        if result.returncode != 0:
            raise RuntimeError(f"GIF generation failed: {result.stderr[:300]}")

        if not os.path.exists(gif_path):
            raise RuntimeError("GIF file was not created")

        return gif_path

    except Exception:
        # Clean up on failure
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
