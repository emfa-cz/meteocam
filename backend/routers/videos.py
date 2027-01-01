"""
Processed videos API endpoints
"""
from fastapi import APIRouter, HTTPException, BackgroundTasks, Query
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from typing import List, Optional
import asyncio
import json
import os
import re
import logging

from ..models import (
    VideoCreate,
    VideoEditRequest,
    VideoMergeRequest,
    VideoResponse,
    BuildEstimateRequest,
    BuildEstimateResponse,
    YoutubeUploadRequest,
    YoutubeUploadSettings,
)
from ..database import get_db, dict_from_row
from ..services.video_processor import process_video, cancel_video, generate_gif
from ..services.video_editor import probe_video, process_video_edit, process_video_merge
from ..services.build_estimator import estimate_build_time
from ..utils import get_now, to_iso
from ..helpers.db_helpers import get_or_404, normalize_favorite, fetch_tags_for_videos, fetch_tags_for_jobs, set_video_tags
from ..helpers.template_vars import build_datetime_vars
from ..helpers.file_helpers import delete_video_files, resolve_video_path, make_relative, cleanup_empty_parents, sanitize_directory_name
from ..helpers.video_path_recovery import is_intact_video_file
from ..services.video_path_repair import recover_and_persist_video_paths
from ..services.video_rename_service import (
    VideoNotFoundError,
    VideoRenameStorageError,
    perform_video_rename,
)
from ..services.event_service import add_event

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/", response_model=VideoResponse, status_code=201)
async def create_video(video: VideoCreate, background_tasks: BackgroundTasks):
    """Create a new processed video from captures.

    The job's overlay render target decides how overlays are handled:
    - 'timelapse' (default): burn the requested overlay into this build
    - 'snapshots': the captures already contain the overlay — render as-is
    - 'both': create two videos — one clean, one from the overlay-baked twins
    """
    with get_db() as conn:
        cursor = conn.cursor()

        # Verify job exists
        job_dict = get_or_404(cursor,
            "SELECT * FROM jobs WHERE id = ?",
            (video.job_id,), "Job not found")

        # Always use the global timelapses path from settings
        from ..services.import_service import get_timelapses_path
        from ..services.text_overlay import job_overlay_config, overlay_target
        videos_path = get_timelapses_path()

        sanitized_job = sanitize_directory_name(job_dict['name'])
        sanitized_video = sanitize_directory_name(video.name)
        if not sanitized_video:
            raise HTTPException(status_code=400, detail="Video name contains only invalid characters")

        overlay_cfg = job_overlay_config(job_dict)
        target = overlay_target(overlay_cfg) if overlay_cfg else None

        if target in ('snapshots', 'both'):
            # The overlay lives in the captures themselves, not in this build.
            requested_overlay = None
        else:
            requested_overlay = video.text_overlay.model_dump() if video.text_overlay else None

        variants = [(sanitized_video, False, requested_overlay)]
        if target == 'both':
            overlay_name = sanitize_directory_name(f"{video.name}_overlay") or f"{sanitized_video}_overlay"
            variants.append((overlay_name, True, None))

        now = to_iso(get_now())
        created_ids = []
        for variant_name, use_snapshot_overlays, variant_overlay in variants:
            # Insert with placeholder path to get the video ID
            cursor.execute("""
                INSERT INTO processed_videos (
                    job_id, job_name, name, file_path, file_size, resolution,
                    framerate, quality, start_capture_id, end_capture_id,
                    start_time, end_time, total_frames, duration_seconds, status,
                    text_overlay, created_at
                ) VALUES (?, ?, ?, '', 0, ?, ?, ?, ?, ?, ?, ?, 0, 0, 'processing', ?, ?)
            """, (
                video.job_id, job_dict['name'], variant_name, video.resolution,
                video.framerate, video.quality, video.start_capture_id,
                video.end_capture_id, video.start_time, video.end_time,
                json.dumps(variant_overlay) if variant_overlay else None,
                now
            ))

            video_id = cursor.lastrowid

            # Create folder structure: {job_id}_{job_name}/{video_id}_{video_name}/
            job_folder = f"{video.job_id}_{sanitized_job}"
            video_folder = f"{video_id}_{variant_name}"
            video_dir = os.path.join(videos_path, job_folder, video_folder)
            os.makedirs(video_dir, exist_ok=True)

            output_path = os.path.join(video_dir, f"{variant_name}.mp4")
            rel_output = make_relative(output_path, videos_path)
            cursor.execute(
                "UPDATE processed_videos SET file_path = ? WHERE id = ?",
                (rel_output, video_id)
            )

            # Set tags if provided
            if video.tag_ids:
                set_video_tags(cursor, video_id, video.tag_ids)

            logger.info(f"Started video processing for job '{job_dict['name']}' (ID: {video.job_id}) - Video: {variant_name}, Resolution: {video.resolution}, FPS: {video.framerate}")

            # Start video processing in background
            background_tasks.add_task(
                process_video,
                video_id=video_id,
                job_dict=job_dict,
                resolution=video.resolution,
                framerate=video.framerate,
                quality=video.quality,
                start_capture_id=video.start_capture_id,
                end_capture_id=video.end_capture_id,
                start_time=video.start_time,
                end_time=video.end_time,
                output_path=output_path,
                text_overlay=variant_overlay,
                use_snapshot_overlays=use_snapshot_overlays,
                encoder=video.encoder
            )
            created_ids.append(video_id)

        cursor.execute("SELECT * FROM processed_videos WHERE id = ?", (created_ids[0],))
        return dict_from_row(cursor.fetchone())


@router.post("/build-estimate", response_model=BuildEstimateResponse)
async def estimate_video_build(request: BuildEstimateRequest):
    """Estimate how long a manual build will take on this server.

    Returns the frame count, output variant count and estimated render time,
    calibrated against recent completed builds when available. Defined before
    the ``/{video_id}`` routes so the literal path is never treated as an id.
    """
    with get_db() as conn:
        cursor = conn.cursor()
        job_dict = get_or_404(cursor,
            "SELECT * FROM jobs WHERE id = ?",
            (request.job_id,), "Job not found")
        return estimate_build_time(
            conn,
            job_dict,
            start_capture_id=request.start_capture_id,
            end_capture_id=request.end_capture_id,
            start_time=request.start_time,
            end_time=request.end_time,
            quality=request.quality,
            encoder=request.encoder,
            text_overlay=request.text_overlay.model_dump() if request.text_overlay else None,
        )


@router.get("/encoders")
async def list_encoders(refresh: bool = Query(False)):
    """Detected ffmpeg encoders, probed with a real test encode."""
    import asyncio
    from ..services import encoders as encoders_module
    result = await asyncio.to_thread(encoders_module.available_encoders, refresh)
    return {"encoders": result, "auto": encoders_module.resolve("auto")}


@router.get("/fonts")
async def list_fonts():
    """List available fonts for text overlay"""
    from ..services.text_overlay import get_available_fonts
    return get_available_fonts()


def _overlay_preview_context(capture_id: Optional[int]) -> dict:
    """Capture data that overlay previews need to mirror a real render.

    `frame_number` is the capture's position in its job when it was taken,
    which is what snapshot baking used for {frame} and {total_frames}.
    """
    context = {
        'file_path': None,
        'weather': None,
        'sunsethue': None,
        'captured_at': None,
        'latitude': None,
        'longitude': None,
        'frame_number': None,
    }
    if not capture_id:
        return context

    with get_db() as conn:
        row = conn.execute(
            "SELECT c.file_path, c.weather, c.sunsethue, c.captured_at, j.latitude, j.longitude, "
            "c.job_id FROM captures c LEFT JOIN jobs j ON j.id = c.job_id "
            "WHERE c.id = ?",
            (capture_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Capture not found")
        (context['file_path'], context['weather'], context['sunsethue'],
         context['captured_at'], context['latitude'], context['longitude'], job_id) = row
        if job_id is not None and context['captured_at']:
            count = conn.execute(
                "SELECT COUNT(*) FROM captures WHERE job_id = ? AND captured_at <= ?",
                (job_id, context['captured_at']),
            ).fetchone()[0]
            context['frame_number'] = count or 1
    return context


def _overlay_preview_variables(
    job_name: str,
    context: dict,
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
) -> dict:
    """Template variables for an overlay preview.

    When previewing a capture, date/time variables come from the capture's
    timestamp (in the server timezone) and weather from the values stored with
    that capture. This mirrors what baking uses and keeps the editor preview
    aligned with the snapshot even when the browser timezone differs. Before
    the first capture, the form's coordinates provide the location instead.
    """
    from ..utils import get_now, parse_iso, get_local_timezone
    from ..helpers.template_vars import WEATHER_OVERLAY_VARS, SUNSETHUE_OVERLAY_VARS
    from ..services.sun import sunrise_sunset
    from ..services.weather import get_current_variables, variables_from_stored
    from ..services.sunsethue import format_forecast

    now = get_now()
    ref_dt = now
    if context.get('captured_at'):
        try:
            ref_dt = parse_iso(context['captured_at'])
        except Exception:
            ref_dt = now

    frame = str(context.get('frame_number') or 1)
    variables = {
        'job_name': job_name,
        'frame': frame,
        'total_frames': frame if context.get('frame_number') else '100',
        **build_datetime_vars(ref_dt),
    }
    for key in (*WEATHER_OVERLAY_VARS, 'sunrise', 'sunset', *SUNSETHUE_OVERLAY_VARS):
        variables[key] = ''

    if context.get('weather'):
        try:
            stored = context['weather']
            if isinstance(stored, str):
                stored = json.loads(stored)
            if isinstance(stored, dict):
                # Handles both the raw Open-Meteo `current` payload written by
                # the capture service and already-formatted older rows.
                stored_variables = variables_from_stored(stored)
                variables.update({k: v for k, v in stored_variables.items() if v})
        except (ValueError, TypeError):
            pass

    if context.get('sunsethue'):
        try:
            stored = context['sunsethue']
            if isinstance(stored, str):
                stored = json.loads(stored)
            if isinstance(stored, dict):
                variables.update(format_forecast(stored))
        except (ValueError, TypeError):
            pass

    # A capture's job location is authoritative. Form coordinates are only a
    # fallback for a preview with no capture (or a job whose location is unset).
    context_latitude, context_longitude = context.get('latitude'), context.get('longitude')
    latitude = context_latitude if context_latitude is not None else latitude
    longitude = context_longitude if context_longitude is not None else longitude
    if latitude is not None and longitude is not None:
        try:
            times = sunrise_sunset(ref_dt.date(), latitude, longitude,
                                   ref_dt.tzinfo or get_local_timezone())
            if times:
                variables['sunrise'] = times[0].strftime('%H:%M')
                variables['sunset'] = times[1].strftime('%H:%M')
        except Exception:
            pass

    # No stored conditions (e.g. preview before the first capture): fall back
    # to the job's current weather so the preview still shows real values.
    if (latitude is not None and longitude is not None
            and not context.get('weather') and not variables.get('temp')):
        try:
            live, _ = get_current_variables(latitude, longitude)
            variables.update({k: v for k, v in live.items() if v})
        except Exception:
            pass

    # Same fallback for a Sunsethue forecast the capture didn't store yet, but
    # only while the frame's day is inside the provider's forecast horizon.
    if (latitude is not None and longitude is not None
            and not context.get('sunsethue') and not variables.get('sunset_quality')):
        try:
            from ..services.sunsethue import get_forecast_variables, is_within_horizon
            if is_within_horizon(ref_dt.date()):
                live, _ = get_forecast_variables(latitude, longitude, ref_dt.date())
                variables.update({k: v for k, v in live.items() if v})
        except Exception:
            pass

    return variables


class TextOverlayPreviewRequest(BaseModel):
    capture_id: Optional[int] = None
    image_data: Optional[str] = None  # Base64-encoded image (from test-url/preview)
    config: dict
    job_name: str = "Sample Job"
    base_only: bool = False  # return the plain image (overlay editor's stage)
    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)


class TextElementPreviewRequest(BaseModel):
    element: dict
    capture_id: Optional[int] = None
    job_name: str = "Sample Job"
    image_height: int = Field(..., ge=1, le=20000)
    image_width: Optional[int] = Field(default=None, ge=1, le=20000)
    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)


@router.post("/text-overlay-preview")
async def text_overlay_preview(request: TextOverlayPreviewRequest):
    """Generate a preview image with text overlay applied"""
    from ..services.text_overlay import render_preview_bytes
    from ..helpers.file_helpers import resolve_capture_path

    if not request.capture_id and not request.image_data:
        raise HTTPException(status_code=400, detail="Either capture_id or image_data required")

    context = _overlay_preview_context(request.capture_id)
    resolved_path = None
    if context['file_path']:
        resolved_path = resolve_capture_path(context['file_path'])
        if not os.path.isfile(resolved_path):
            raise HTTPException(status_code=404, detail="Capture image file not found on disk")

    if request.base_only:
        # The overlay editor uses this as its WYSIWYG stage background.
        try:
            preview_bytes = render_preview_bytes(
                image_path=resolved_path,
                image_data=request.image_data,
                config={'enabled': False},
                variables={},
            )
            return Response(content=preview_bytes, media_type="image/jpeg")
        except Exception as e:
            logger.error(f"Base preview error: {e}", exc_info=True)
            raise HTTPException(status_code=500, detail="Preview generation failed")

    variables = _overlay_preview_variables(
        request.job_name, context,
        latitude=request.latitude, longitude=request.longitude,
    )

    try:
        preview_bytes = render_preview_bytes(
            image_path=resolved_path,
            image_data=request.image_data,
            config=request.config,
            variables=variables,
        )
        return Response(content=preview_bytes, media_type="image/jpeg")
    except Exception as e:
        logger.error(f"Text overlay preview error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Preview generation failed: {str(e)}")


@router.post("/text-overlay-element-preview")
async def text_overlay_element_preview(request: TextElementPreviewRequest):
    """Render one overlay text element as a transparent PNG.

    The overlay editor displays these exact PIL-rendered pixels instead of
    approximating text in the browser, so the WYSIWYG stage uses the same
    font, size, padding, background and line spacing as a real capture.
    """
    from io import BytesIO
    from ..services.text_overlay import render_text_element_preview

    context = _overlay_preview_context(request.capture_id)
    variables = _overlay_preview_variables(
        request.job_name, context,
        latitude=request.latitude, longitude=request.longitude,
    )

    try:
        layer = render_text_element_preview(
            request.element, variables, request.image_height, request.image_width,
        )
    except Exception as e:
        logger.error(f"Text element preview error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Element preview generation failed")

    if layer is None:
        return Response(status_code=204)

    buf = BytesIO()
    layer.save(buf, format="PNG", optimize=True)
    return Response(
        content=buf.getvalue(),
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/", response_model=List[VideoResponse])
async def list_videos(
    job_id: Optional[int] = Query(None, description="Filter by job ID"),
    status: Optional[str] = Query(None, description="Filter by status"),
    favorites_only: bool = Query(False, description="Show only favorites"),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0)
):
    """List all processed videos with optional filtering"""
    with get_db() as conn:
        cursor = conn.cursor()

        query = """
            SELECT v.*, COALESCE(v.job_name, j.name) as job_name
            FROM processed_videos v
            LEFT JOIN jobs j ON v.job_id = j.id
            WHERE 1=1
        """
        params = []

        if job_id is not None:
            query += " AND v.job_id = ?"
            params.append(job_id)

        if status is not None:
            query += " AND v.status = ?"
            params.append(status)

        if favorites_only:
            query += " AND v.is_favorite = 1"

        query += " ORDER BY v.created_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        cursor.execute(query, params)
        rows = cursor.fetchall()
        video_ids = [row['id'] for row in rows]

        # Batch-fetch video-specific tags
        video_tags_map = fetch_tags_for_videos(cursor, video_ids)

        # Batch-fetch inherited job tags
        job_ids = list(set(row['job_id'] for row in rows if row['job_id']))
        job_tags_map = fetch_tags_for_jobs(cursor, job_ids) if job_ids else {}

        videos = []
        for row in rows:
            video_dict = dict_from_row(row)
            normalize_favorite(video_dict)
            # Merge own tags + inherited job tags (deduplicate by id)
            own_tags = video_tags_map.get(video_dict['id'], [])
            inherited_tags = job_tags_map.get(video_dict.get('job_id'), [])
            seen_ids = set()
            merged = []
            for t in own_tags + inherited_tags:
                if t['id'] not in seen_ids:
                    seen_ids.add(t['id'])
                    merged.append(t)
            video_dict['tags'] = merged
            videos.append(video_dict)
        return videos


@router.get("/download-multiple")
async def download_multiple_videos(ids: str = Query(..., description="Comma-separated video IDs")):
    """Download one or more videos. Single video returns mp4, multiple returns a streamed zip."""
    try:
        video_ids = [int(x.strip()) for x in ids.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid video ID format")

    if not video_ids:
        raise HTTPException(status_code=400, detail="No video IDs provided")

    with get_db() as conn:
        cursor = conn.cursor()
        placeholders = ",".join("?" for _ in video_ids)
        cursor.execute(
            f"SELECT id, file_path, thumbnail_path, file_size, name, status "
            f"FROM processed_videos WHERE id IN ({placeholders})",
            video_ids
        )
        videos = [dict_from_row(row) for row in cursor.fetchall()]

    completed = [v for v in videos if v["status"] == "completed"]
    if not completed:
        raise HTTPException(status_code=400, detail="No completed videos found for the given IDs")

    ready = []
    for v in completed:
        file_path = v["file_path"]
        abs_path = resolve_video_path(file_path)
        if not is_intact_video_file(abs_path, v.get("file_size")):
            file_path, _ = await asyncio.to_thread(
                recover_and_persist_video_paths,
                v["id"], file_path, v.get("thumbnail_path"), v.get("file_size"),
            )
            abs_path = resolve_video_path(file_path)
        if os.path.isfile(abs_path):
            ready.append((v["name"], abs_path))

    if not ready:
        raise HTTPException(status_code=404, detail="No video files found on disk")

    if len(ready) == 1:
        name, path = ready[0]
        return FileResponse(path, media_type="video/mp4", filename=f"{name}.mp4")

    import zipstream
    import time

    ts = int(time.time())
    zip_name = f"timelapses_{ts}.zip"

    zs = zipstream.ZipStream(compress_type=zipstream.ZIP_STORED)
    for name, path in ready:
        zs.add_path(path, f"{name}.mp4")

    return StreamingResponse(
        zs,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{zip_name}"'},
    )


# ---------------------------------------------------------------------------
# Timelapse editing: trim / retime one video, or merge several into one
# ---------------------------------------------------------------------------

def _validate_edited_name(raw_name: str):
    """Return (display_name, sanitized_name) or raise 400."""
    name = (raw_name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name must not be empty")
    sanitized = sanitize_directory_name(name)
    if not sanitized:
        raise HTTPException(status_code=400, detail="Name contains only invalid characters")
    if len(sanitized.encode("utf-8")) > 200:
        raise HTTPException(status_code=400, detail="Name is too long (max 200 characters)")
    return name, sanitized


def _valid_tag_ids(cursor, tag_ids):
    if not tag_ids:
        return []
    unique_ids = list(dict.fromkeys(tag_ids))
    placeholders = ",".join("?" * len(unique_ids))
    cursor.execute(f"SELECT id FROM tags WHERE id IN ({placeholders})", unique_ids)
    valid = {row[0] for row in cursor.fetchall()}
    return [tid for tid in unique_ids if tid in valid]


def _fetch_video_response(cursor, video_id: int) -> dict:
    video = dict_from_row(cursor.execute("""
        SELECT v.*, COALESCE(v.job_name, j.name) AS job_name
        FROM processed_videos v
        LEFT JOIN jobs j ON v.job_id = j.id
        WHERE v.id = ?
    """, (video_id,)).fetchone())
    normalize_favorite(video)
    own_tags = fetch_tags_for_videos(cursor, [video_id]).get(video_id, [])
    inherited_tags = (
        fetch_tags_for_jobs(cursor, [video["job_id"]]).get(video["job_id"], [])
        if video.get("job_id") else []
    )
    seen = set()
    merged = []
    for tag in own_tags + inherited_tags:
        if tag["id"] not in seen:
            seen.add(tag["id"])
            merged.append(tag)
    video["tags"] = merged
    return video


async def _prepare_source_video(video_id: int) -> dict:
    """Fetch a completed source video and resolve its real file on disk."""
    with get_db() as conn:
        row = conn.execute("""
            SELECT v.*, COALESCE(v.job_name, j.name) AS resolved_job_name
            FROM processed_videos v
            LEFT JOIN jobs j ON v.job_id = j.id
            WHERE v.id = ?
        """, (video_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Video {video_id} not found")
    source = dict_from_row(row)
    if source.get("status") != "completed":
        raise HTTPException(
            status_code=400,
            detail=f"Video '{source['name']}' must be completed before editing",
        )

    file_path = source.get("file_path") or ""
    abs_path = resolve_video_path(file_path)
    if not is_intact_video_file(abs_path, source.get("file_size")):
        file_path, thumbnail_path = await asyncio.to_thread(
            recover_and_persist_video_paths,
            video_id,
            file_path,
            source.get("thumbnail_path"),
            source.get("file_size"),
        )
        abs_path = resolve_video_path(file_path)
        if thumbnail_path:
            source["thumbnail_path"] = thumbnail_path
    if not os.path.isfile(abs_path):
        raise HTTPException(
            status_code=400,
            detail=f"Video file not found on disk for '{source['name']}'",
        )
    source["abs_path"] = abs_path
    source["resolved_job_name"] = (
        source.get("resolved_job_name") or source.get("job_name")
    )
    return source


def _create_edited_video_row(
    cursor,
    videos_path: str,
    *,
    name: str,
    sanitized_name: str,
    job_id,
    job_name,
    resolution: str,
    framerate: int,
    quality: str,
    build_source: str,
    tag_ids,
):
    """Insert the processing record and return (video_id, absolute output path)."""
    if job_id and job_name:
        job_folder = f"{job_id}_{sanitize_directory_name(job_name) or 'job'}"
    else:
        job_folder = "edited"
    now = to_iso(get_now())
    cursor.execute("""
        INSERT INTO processed_videos (
            job_id, job_name, name, file_path, file_size, resolution,
            framerate, quality, total_frames, duration_seconds, status,
            progress, build_source, created_at
        ) VALUES (?, ?, ?, '', 0, ?, ?, ?, 0, 0, 'processing', 0, ?, ?)
    """, (
        job_id, job_name, name, resolution or "", framerate, quality,
        build_source, now,
    ))
    video_id = cursor.lastrowid

    video_dir = os.path.join(
        videos_path, job_folder, f"{video_id}_{sanitized_name}"
    )
    os.makedirs(video_dir, exist_ok=True)
    output_path = os.path.join(video_dir, f"{sanitized_name}.mp4")
    rel_output = make_relative(output_path, videos_path)
    cursor.execute(
        "UPDATE processed_videos SET file_path = ? WHERE id = ?",
        (rel_output, video_id),
    )
    valid_tags = _valid_tag_ids(cursor, tag_ids)
    if valid_tags:
        set_video_tags(cursor, video_id, valid_tags)
    return video_id, output_path


@router.post("/merge", response_model=VideoResponse, status_code=201)
async def merge_videos(request: VideoMergeRequest, background_tasks: BackgroundTasks):
    """Merge several completed timelapses into a new video, in the given order."""
    name, sanitized_name = _validate_edited_name(request.name)

    ordered_ids = list(dict.fromkeys(request.video_ids))
    if len(ordered_ids) < 2:
        raise HTTPException(
            status_code=400, detail="Select at least two different videos to merge"
        )

    sources = []
    for video_id in ordered_ids:
        sources.append(await _prepare_source_video(video_id))

    # Probe every source for its duration and frame geometry. Fall back to the
    # stored metadata when ffprobe can't report a value.
    infos = []
    for source in sources:
        info = await asyncio.to_thread(probe_video, source["abs_path"]) or {}
        infos.append(info)

    first_info = infos[0]
    first_source = sources[0]

    if request.resolution:
        try:
            width, height = (
                int(part) for part in request.resolution.lower().split("x", 1)
            )
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid resolution format")
    else:
        width = first_info.get("width")
        height = first_info.get("height")
        if not width or not height:
            match = re.match(
                r"^(\d+)x(\d+)$", str(first_source.get("resolution") or "")
            )
            if match:
                width, height = int(match.group(1)), int(match.group(2))
    if not width or not height:
        raise HTTPException(
            status_code=400,
            detail=f"Could not determine resolution of '{first_source['name']}'",
        )
    if width < 1 or height < 1:
        raise HTTPException(
            status_code=400, detail="Resolution must have positive dimensions"
        )
    width = max(2, int(width) - (int(width) % 2))
    height = max(2, int(height) - (int(height) % 2))

    if request.framerate:
        framerate = float(request.framerate)
    else:
        framerate = (
            first_info.get("fps")
            or first_source.get("framerate")
            or 30
        )
        framerate = round(float(framerate), 3)
    if framerate <= 0:
        framerate = 30.0

    total_duration = 0.0
    for source, info in zip(sources, infos):
        duration = info.get("duration") or source.get("duration_seconds") or 0
        try:
            duration = float(duration)
        except (TypeError, ValueError):
            duration = 0.0
        if duration <= 0:
            raise HTTPException(
                status_code=400,
                detail=f"Could not determine duration of '{source['name']}'",
            )
        total_duration += duration

    # Inherit the job only when every source belongs to the same job.
    source_job_ids = {source.get("job_id") for source in sources}
    if len(source_job_ids) == 1 and None not in source_job_ids:
        job_id = next(iter(source_job_ids))
        job_name = first_source.get("resolved_job_name") or first_source.get("job_name")
    else:
        job_id, job_name = None, None

    from ..services.import_service import get_timelapses_path
    videos_path = get_timelapses_path()

    with get_db() as conn:
        cursor = conn.cursor()
        video_id, output_path = _create_edited_video_row(
            cursor,
            videos_path,
            name=name,
            sanitized_name=sanitized_name,
            job_id=job_id,
            job_name=job_name,
            resolution=f"{width}x{height}",
            framerate=max(1, int(round(framerate))),
            quality=request.quality,
            build_source="merged",
            tag_ids=request.tag_ids,
        )
        response = _fetch_video_response(cursor, video_id)

    logger.info(
        f"Started merging {len(sources)} videos into '{name}' (ID: {video_id})"
    )
    background_tasks.add_task(
        process_video_merge,
        video_id=video_id,
        source_video_ids=ordered_ids,
        source_paths=[source["abs_path"] for source in sources],
        output_path=output_path,
        width=width,
        height=height,
        framerate=framerate,
        expected_duration=total_duration,
        quality=request.quality,
        encoder=request.encoder,
        delete_sources=request.delete_sources,
    )
    return response


@router.post("/{video_id}/edit", response_model=VideoResponse, status_code=201)
async def edit_video(
    video_id: int,
    request: VideoEditRequest,
    background_tasks: BackgroundTasks,
):
    """Trim and/or change the playback speed of one completed timelapse."""
    name, sanitized_name = _validate_edited_name(request.name)
    source = await _prepare_source_video(video_id)

    info = await asyncio.to_thread(probe_video, source["abs_path"]) or {}
    duration = info.get("duration") or source.get("duration_seconds") or 0
    try:
        duration = float(duration)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        raise HTTPException(
            status_code=400,
            detail=f"Could not determine duration of '{source['name']}'",
        )

    start_seconds = float(request.start_seconds or 0.0)
    if request.end_seconds is None:
        end_seconds = duration
    else:
        end_seconds = float(request.end_seconds)
        if end_seconds > duration + 0.5:
            raise HTTPException(
                status_code=400,
                detail=f"End time exceeds video duration ({duration:.2f}s)",
            )
        end_seconds = min(end_seconds, duration)
    if start_seconds >= duration:
        raise HTTPException(
            status_code=400, detail="Start time must be before the end of the video"
        )
    if end_seconds <= start_seconds:
        raise HTTPException(
            status_code=400, detail="End time must be after start time"
        )
    if end_seconds - start_seconds < 0.05:
        raise HTTPException(
            status_code=400, detail="Selected range is too short"
        )

    source_fps = info.get("fps") or source.get("framerate") or 30
    resolution = source.get("resolution") or ""
    if info.get("width") and info.get("height"):
        resolution = f"{info['width']}x{info['height']}"

    from ..services.import_service import get_timelapses_path
    videos_path = get_timelapses_path()

    with get_db() as conn:
        cursor = conn.cursor()
        new_video_id, output_path = _create_edited_video_row(
            cursor,
            videos_path,
            name=name,
            sanitized_name=sanitized_name,
            job_id=source.get("job_id"),
            job_name=source.get("resolved_job_name") or source.get("job_name"),
            resolution=resolution,
            framerate=max(1, int(round(float(source_fps)))),
            quality=request.quality,
            build_source="edited",
            tag_ids=request.tag_ids,
        )
        response = _fetch_video_response(cursor, new_video_id)

    logger.info(
        f"Started editing video '{source['name']}' (ID: {video_id}) into "
        f"'{name}' (ID: {new_video_id}); range={start_seconds:.2f}-{end_seconds:.2f}s, "
        f"speed={request.speed}x"
    )
    background_tasks.add_task(
        process_video_edit,
        video_id=new_video_id,
        source_video_id=video_id,
        source_path=source["abs_path"],
        output_path=output_path,
        start_seconds=start_seconds,
        end_seconds=end_seconds,
        speed=request.speed,
        quality=request.quality,
        encoder=request.encoder,
        source_fps=source_fps,
        delete_source=request.delete_source,
    )
    return response


@router.get("/{video_id}", response_model=VideoResponse)
async def get_video(video_id: int):
    """Get a specific video by ID"""
    with get_db() as conn:
        cursor = conn.cursor()
        video_dict = get_or_404(cursor, """
            SELECT v.*, COALESCE(v.job_name, j.name) as job_name
            FROM processed_videos v
            LEFT JOIN jobs j ON v.job_id = j.id
            WHERE v.id = ?
        """, (video_id,), "Video not found")
        normalize_favorite(video_dict)
        # Merge own tags + inherited job tags
        own_tags = fetch_tags_for_videos(cursor, [video_id]).get(video_id, [])
        inherited_tags = fetch_tags_for_jobs(cursor, [video_dict['job_id']]).get(video_dict.get('job_id'), []) if video_dict.get('job_id') else []
        seen_ids = set()
        merged = []
        for t in own_tags + inherited_tags:
            if t['id'] not in seen_ids:
                seen_ids.add(t['id'])
                merged.append(t)
        video_dict['tags'] = merged
        return video_dict


class VideoRenameRequest(BaseModel):
    name: str


@router.patch("/{video_id}", response_model=VideoResponse)
async def rename_video(video_id: int, body: VideoRenameRequest):
    """Rename a timelapse's display name and its folder/files on disk.

    The disk work runs in a worker thread and uses only same-directory atomic
    renames (never copying the multi-hundred-MB video), so a slow network mount
    can no longer freeze the whole web UI. Stale/partial states left by older
    rename attempts are located first and consolidated into the canonical
    ``{video_id}_{name}/{name}.mp4`` layout; failed disk or DB steps roll back
    so the timelapse never becomes unplayable or disappears. Repeating the same
    name also syncs the files left behind by metadata-only versions.
    """
    new_name = body.name.strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="Name must not be empty")

    sanitized = sanitize_directory_name(new_name)
    if not sanitized:
        raise HTTPException(status_code=400, detail="Name contains only invalid characters")
    if len(sanitized.encode("utf-8")) > 200:
        raise HTTPException(status_code=400, detail="Name is too long (max 200 characters)")

    try:
        await asyncio.to_thread(
            perform_video_rename, video_id, new_name, sanitized
        )
    except VideoNotFoundError:
        raise HTTPException(status_code=404, detail="Video not found")
    except VideoRenameStorageError as e:
        raise HTTPException(status_code=500, detail=str(e))

    with get_db() as conn:
        cursor = conn.cursor()
        video_dict = dict_from_row(cursor.execute("""
            SELECT v.*, COALESCE(v.job_name, j.name) as job_name
            FROM processed_videos v LEFT JOIN jobs j ON v.job_id = j.id
            WHERE v.id = ?
        """, (video_id,)).fetchone())
        normalize_favorite(video_dict)
        video_dict['tags'] = fetch_tags_for_videos(cursor, [video_id]).get(video_id, [])
        return video_dict


class VideoJobLinkRequest(BaseModel):
    job_id: Optional[int] = None


@router.put("/{video_id}/job", response_model=VideoResponse)
async def update_video_job(video_id: int, body: VideoJobLinkRequest):
    """Update the job association for a video. Set job_id to null to unlink."""
    with get_db() as conn:
        cursor = conn.cursor()
        get_or_404(cursor,
            "SELECT id FROM processed_videos WHERE id = ?",
            (video_id,), "Video not found")

        job_name = None
        if body.job_id is not None:
            job = get_or_404(cursor,
                "SELECT id, name FROM jobs WHERE id = ?",
                (body.job_id,), "Job not found")
            job_name = job['name']

        cursor.execute(
            "UPDATE processed_videos SET job_id = ?, job_name = ? WHERE id = ?",
            (body.job_id, job_name, video_id)
        )

        video_dict = dict_from_row(cursor.execute("""
            SELECT v.*, COALESCE(v.job_name, j.name) as job_name
            FROM processed_videos v LEFT JOIN jobs j ON v.job_id = j.id
            WHERE v.id = ?
        """, (video_id,)).fetchone())
        normalize_favorite(video_dict)
        video_dict['tags'] = fetch_tags_for_videos(cursor, [video_id]).get(video_id, [])

        logger.info(f"Updated video {video_id} job link: job_id={body.job_id}")
        return video_dict


@router.get("/{video_id}/check")
async def check_video_file(video_id: int):
    """Check if video file exists and is accessible"""
    with get_db() as conn:
        cursor = conn.cursor()
        vid = get_or_404(cursor,
            "SELECT file_path, thumbnail_path, file_size, status FROM processed_videos WHERE id = ?",
            (video_id,), "Video not found")

        if vid['status'] != "completed":
            return {"accessible": False, "reason": "Video is still processing"}
        file_path = vid['file_path']
        thumbnail_path = vid['thumbnail_path']
        file_size = vid['file_size']

    abs_path = resolve_video_path(file_path)
    if not is_intact_video_file(abs_path, file_size):
        file_path, _ = await asyncio.to_thread(
            recover_and_persist_video_paths, video_id, file_path, thumbnail_path, file_size,
        )
        abs_path = resolve_video_path(file_path)
    if not os.path.isfile(abs_path):
        return {"accessible": False, "reason": "Video file not found on disk"}

    if not os.access(abs_path, os.R_OK):
        return {"accessible": False, "reason": "No read permission for video file"}

    return {"accessible": True, "reason": None}


@router.get("/{video_id}/thumbnail")
async def get_video_thumbnail(video_id: int):
    """Get the thumbnail image for a video"""
    with get_db() as conn:
        cursor = conn.cursor()
        vid = get_or_404(cursor,
            "SELECT file_path, thumbnail_path, file_size, status FROM processed_videos WHERE id = ?",
            (video_id,), "Video not found")

        file_path = vid['file_path']
        thumbnail_path = vid['thumbnail_path']
        file_size = vid['file_size']

    def _thumb_available(path: str) -> bool:
        if not path:
            return False
        abs_p = resolve_video_path(path)
        try:
            return os.path.isfile(abs_p) and os.path.getsize(abs_p) > 0
        except OSError:
            return False

    abs_thumb = resolve_video_path(thumbnail_path) if thumbnail_path else ""
    if not _thumb_available(thumbnail_path):
        _, thumbnail_path = await asyncio.to_thread(
            recover_and_persist_video_paths, video_id, file_path, thumbnail_path, file_size,
        )
        abs_thumb = resolve_video_path(thumbnail_path) if thumbnail_path else ""
    if not thumbnail_path or not _thumb_available(thumbnail_path):
        raise HTTPException(status_code=404, detail="Thumbnail not available")

    from ..services.video_thumbnail import thumbnail_media_type
    return FileResponse(abs_thumb, media_type=thumbnail_media_type(abs_thumb))


@router.get("/{video_id}/download")
async def download_video(video_id: int):
    """Download a processed video file"""
    with get_db() as conn:
        cursor = conn.cursor()
        vid = get_or_404(cursor,
            "SELECT file_path, thumbnail_path, file_size, name, status FROM processed_videos WHERE id = ?",
            (video_id,), "Video not found")

        if vid['status'] != "completed":
            raise HTTPException(status_code=400, detail="Video is not ready for download")
        file_path = vid['file_path']
        thumbnail_path = vid['thumbnail_path']
        file_size = vid['file_size']
        name = vid['name']

    abs_path = resolve_video_path(file_path)
    if not is_intact_video_file(abs_path, file_size):
        file_path, _ = await asyncio.to_thread(
            recover_and_persist_video_paths, video_id, file_path, thumbnail_path, file_size,
        )
        abs_path = resolve_video_path(file_path)
    if not os.path.isfile(abs_path):
        raise HTTPException(status_code=404, detail="Video file not found on disk")

    return FileResponse(
        abs_path,
        media_type="video/mp4",
        filename=f"{name.replace(' ', '_')}.mp4"
    )


@router.get("/{video_id}/gif")
async def download_video_as_gif(
    video_id: int,
    loop: bool = Query(True, description="Loop the GIF infinitely"),
):
    """Generate and download a video as an optimized GIF"""
    import shutil

    with get_db() as conn:
        cursor = conn.cursor()
        vid = get_or_404(cursor,
            "SELECT file_path, thumbnail_path, file_size, name, status FROM processed_videos WHERE id = ?",
            (video_id,), "Video not found")

        if vid['status'] != "completed":
            raise HTTPException(status_code=400, detail="Video is not ready")
        file_path = vid['file_path']
        thumbnail_path = vid['thumbnail_path']
        file_size = vid['file_size']
        name = vid['name']

    abs_path = resolve_video_path(file_path)
    if not is_intact_video_file(abs_path, file_size):
        file_path, _ = await asyncio.to_thread(
            recover_and_persist_video_paths, video_id, file_path, thumbnail_path, file_size,
        )
        abs_path = resolve_video_path(file_path)
    if not os.path.isfile(abs_path):
        raise HTTPException(status_code=404, detail="Video file not found on disk")

    try:
        gif_path = generate_gif(abs_path, loop=loop)
    except Exception as e:
        logger.error(f"GIF generation failed for video {video_id}: {e}")
        raise HTTPException(status_code=500, detail="GIF generation failed")

    tmp_dir = os.path.dirname(gif_path)

    def cleanup():
        shutil.rmtree(tmp_dir, ignore_errors=True)

    from starlette.background import BackgroundTask
    return FileResponse(
        gif_path,
        media_type="image/gif",
        filename=f"{vid['name'].replace(' ', '_')}.gif",
        background=BackgroundTask(cleanup),
    )


@router.post("/{video_id}/cancel")
async def cancel_video_build(video_id: int):
    """Cancel an in-progress video build"""
    with get_db() as conn:
        cursor = conn.cursor()
        vid = get_or_404(cursor,
            "SELECT id, status FROM processed_videos WHERE id = ?",
            (video_id,), "Video not found")
        if vid['status'] != 'processing':
            raise HTTPException(status_code=400, detail="Video is not currently processing")

    if cancel_video(video_id):
        return {"status": "cancelled"}
    raise HTTPException(status_code=400, detail="No active build process found")


@router.delete("/{video_id}", status_code=204)
async def delete_video(video_id: int):
    """Delete a processed video"""
    with get_db() as conn:
        cursor = conn.cursor()

        vid = get_or_404(cursor,
            "SELECT name, file_path, thumbnail_path FROM processed_videos WHERE id = ?",
            (video_id,), "Video not found")

        # Delete files
        abs_fp = resolve_video_path(vid['file_path'])
        abs_thumb = resolve_video_path(vid['thumbnail_path']) if vid.get('thumbnail_path') else None
        delete_video_files(abs_fp, abs_thumb)

        # Clean up empty parent folders
        from ..services.import_service import get_timelapses_path
        cleanup_empty_parents(abs_fp, get_timelapses_path())

        # Delete record
        cursor.execute("DELETE FROM processed_videos WHERE id = ?", (video_id,))

        add_event(f"Video '{vid['name']}' deleted", "video", {"video_id": video_id})
        logger.info(f"Deleted video '{vid['name']}' (ID: {video_id})")


class BulkDeleteRequest(BaseModel):
    video_ids: List[int]


@router.post("/delete-multiple")
async def delete_multiple_videos(request: BulkDeleteRequest):
    """Delete multiple processed videos"""
    deleted = 0
    deleted_names = []

    with get_db() as conn:
        cursor = conn.cursor()

        for video_id in request.video_ids:
            from ..helpers.db_helpers import fetch_one
            vid = fetch_one(cursor,
                "SELECT name, file_path, thumbnail_path FROM processed_videos WHERE id = ?",
                (video_id,))
            if not vid:
                continue

            delete_video_files(
                resolve_video_path(vid['file_path']),
                resolve_video_path(vid['thumbnail_path']) if vid.get('thumbnail_path') else None
            )
            _abs_fp = resolve_video_path(vid['file_path'])
            from ..services.import_service import get_timelapses_path
            cleanup_empty_parents(_abs_fp, get_timelapses_path())

            cursor.execute("DELETE FROM processed_videos WHERE id = ?", (video_id,))
            deleted += 1
            deleted_names.append(vid['name'])
            logger.info(f"Deleted video '{vid['name']}' (ID: {video_id})")

    if deleted == 1:
        add_event(f"Video '{deleted_names[0]}' deleted", "video")
    elif deleted > 1:
        add_event(f"{deleted} videos deleted", "video")

    return {"deleted": deleted, "requested": len(request.video_ids)}


class BulkFavoriteRequest(BaseModel):
    ids: List[int]
    is_favorite: bool = True


@router.post("/favorite")
async def set_video_favorites(request: BulkFavoriteRequest):
    """Set or unset favorite status on multiple videos"""
    if not request.ids:
        raise HTTPException(status_code=400, detail="No video IDs provided")

    value = 1 if request.is_favorite else 0
    placeholders = ','.join('?' * len(request.ids))

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            f"UPDATE processed_videos SET is_favorite = ? WHERE id IN ({placeholders})",
            [value] + request.ids
        )
        updated = cursor.rowcount

    return {"updated": updated, "requested": len(request.ids)}


class VideoTagsRequest(BaseModel):
    tag_ids: List[int]


@router.put("/{video_id}/tags")
async def update_video_tags(video_id: int, request: VideoTagsRequest):
    """Set tags on a video"""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM processed_videos WHERE id = ?", (video_id,))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Video not found")
        if request.tag_ids:
            placeholders = ','.join('?' * len(request.tag_ids))
            cursor.execute(f"SELECT id FROM tags WHERE id IN ({placeholders})", request.tag_ids)
            valid_ids = {row[0] for row in cursor.fetchall()}
            invalid = [tid for tid in request.tag_ids if tid not in valid_ids]
            if invalid:
                raise HTTPException(status_code=400, detail=f"Invalid tag IDs: {invalid}")
        set_video_tags(cursor, video_id, request.tag_ids)
        tags = fetch_tags_for_videos(cursor, [video_id]).get(video_id, [])
        return {"tags": tags}


@router.get("/{video_id}/youtube/settings", response_model=YoutubeUploadSettings)
async def youtube_upload_settings(video_id: int):
    """Return the YouTube metadata a manual upload would use.

    Pre-fills the detail-page form: for jobs with auto-upload configured this
    is the job's settings (templates rendered for this video); otherwise the
    global defaults. The user can still edit every field before uploading.
    """
    from ..services.youtube_upload import build_upload_settings, is_configured

    with get_db() as conn:
        cursor = conn.cursor()
        row = cursor.execute(
            "SELECT * FROM processed_videos WHERE id = ?", (video_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Video not found")
        video = dict_from_row(row)
        job = {}
        if video.get("job_id"):
            job_row = cursor.execute(
                "SELECT * FROM jobs WHERE id = ?", (video["job_id"],)
            ).fetchone()
            if job_row:
                job = dict_from_row(job_row)

    settings = build_upload_settings(video, job)
    settings["configured"] = is_configured()
    settings["job_auto_upload"] = bool(job.get("youtube_upload_enabled"))
    return settings


@router.post("/{video_id}/youtube/upload")
async def youtube_upload_video(video_id: int, request: Optional[YoutubeUploadRequest] = None):
    """Queue a completed video for YouTube upload (or retry a failed one).

    Auto-upload jobs do this automatically after a build; this endpoint lets
    the user upload (or retry) a single video from its detail page, optionally
    overriding the title, description, visibility and other metadata.
    """
    from ..services.youtube_upload import enqueue_upload, is_configured, YouTubeUploadError

    request = request or YoutubeUploadRequest()

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT status, youtube_upload_status FROM processed_videos WHERE id = ?",
            (video_id,),
        )
        row = cursor.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Video not found")
    if row["status"] != "completed":
        raise HTTPException(status_code=400, detail="Only completed timelapse videos can be uploaded")
    if row["youtube_upload_status"] in ("pending", "uploading"):
        raise HTTPException(status_code=409, detail="This video is already queued for upload")

    if not is_configured():
        raise HTTPException(
            status_code=400,
            detail="YouTube upload is not configured. Add OAuth credentials in Settings > YouTube Upload.",
        )

    if request.title is not None and not request.title.strip():
        raise HTTPException(status_code=400, detail="The YouTube title cannot be empty")

    # Persist the (edited) metadata so the upload worker — and a later retry —
    # uses exactly what the user reviewed.
    overrides = {
        "youtube_title": request.title.strip() if request.title is not None else None,
        "youtube_description": request.description,
        "youtube_privacy_status": request.privacy_status,
        "youtube_category_id": request.category_id.strip() if request.category_id else None,
        "youtube_tags": request.tags,
        "youtube_playlist_id": request.playlist_id.strip() if request.playlist_id is not None else None,
        "youtube_made_for_kids": None if request.made_for_kids is None else (1 if request.made_for_kids else 0),
        "youtube_upload_thumbnail": None if request.upload_thumbnail is None else (1 if request.upload_thumbnail else 0),
    }
    overrides = {k: v for k, v in overrides.items() if v is not None}
    if overrides:
        assignments = ", ".join(f"{col} = ?" for col in overrides)
        with get_db() as conn:
            conn.execute(
                f"UPDATE processed_videos SET {assignments} WHERE id = ?",
                [*overrides.values(), video_id],
            )

    try:
        enqueue_upload(video_id)
    except YouTubeUploadError as e:
        raise HTTPException(status_code=400, detail=str(e))

    logger.info(f"Video {video_id} queued for YouTube upload")
    return {"status": "pending", "message": "Video queued for YouTube upload"}

