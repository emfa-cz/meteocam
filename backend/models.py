"""
Pydantic models for request/response validation
"""
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime, timedelta
from enum import Enum
import re

# Accepts 'H:MM' through 'HH:MM' — same pattern used for time windows
TIME_OF_DAY_PATTERN = re.compile(r'^([01]?[0-9]|2[0-3]):[0-5][0-9]$')


def validate_time_of_day(value: Optional[str], field_name: str = "Time") -> Optional[str]:
    """Validate an optional HH:MM time-of-day string. Empty/None passes through."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if not TIME_OF_DAY_PATTERN.match(value):
        raise ValueError(f"{field_name} must be in HH:MM format (e.g., '23:15')")
    return value


class StreamType(str, Enum):
    HTTP = "http"
    RTSP = "rtsp"
    DEVICE = "device"
    YOUTUBE = "youtube"


class JobStatus(str, Enum):
    ACTIVE = "active"
    SLEEPING = "sleeping"  # Active but outside time window
    DISABLED = "disabled"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class VideoStatus(str, Enum):
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class JobCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    url: str = Field(..., max_length=2048, description="HTTP/RTSP stream URL or /dev/video* device path")
    stream_type: StreamType
    source_mode: str = Field(default="auto", pattern=r"^(auto|stream|image)$",
                             description="HTTP source kind: 'auto' detects once, 'stream' captures every interval, 'image' stores only when the remote image changes")
    start_datetime: datetime
    end_datetime: Optional[datetime] = None
    interval_seconds: float = Field(..., ge=0.1, description="Capture interval in seconds (minimum 0.1)")
    framerate: int = Field(default=30, gt=0)
    naming_pattern: Optional[str] = None
    time_window_enabled: bool = Field(default=False, description="Enable daily time window for captures")
    time_window_start: Optional[str] = Field(None, description="Start time in HH:MM format (e.g., '08:00')")
    time_window_end: Optional[str] = Field(None, description="End time in HH:MM format (e.g., '20:00')")
    warning_threshold: int = Field(default=3, ge=1, le=50, description="Consecutive failures before warning state")
    auto_build_enabled: bool = Field(default=False, description="Enable automatic timelapse builds")
    auto_build_interval_hours: int = Field(default=168, ge=1, le=8760, description="Hours between auto-builds")
    auto_build_time: Optional[str] = Field(None, description="Build every day at this local time in HH:MM format (e.g. '23:15'). Overrides the interval when set.")
    auto_build_fps: int = Field(default=30, gt=0, description="FPS for auto-built videos")
    auto_build_quality: str = Field(default="medium", pattern=r"^(low|medium|high|maximum)$")
    auto_build_resolution: str = Field(default="native", pattern=r"^(native|\d+x\d+)$")
    auto_build_text_overlay: Optional[str] = None  # JSON string of TextOverlayConfig
    capture_quality: str = Field(default="maximum", pattern=r"^(maximum|high|medium|low)$", description="Capture image quality preset")
    capture_resolution: str = Field(default="native", pattern=r"^(native|\d+x\d+)$", description="Capture resolution: 'native' or 'WxH'")
    retention_days: int = Field(default=0, ge=0, le=3650, description="Auto-delete snapshots older than this many days. 0 keeps snapshots forever.")
    dashboard_enabled: bool = Field(default=False, description="Pin this job's latest snapshot to the dashboard (max 3 jobs)")
    snapshot_public: bool = Field(default=False, description="Serve this job's /<slug> snapshot URL without requiring an API key")
    latitude: Optional[float] = Field(default=None, ge=-90, le=90, description="Location latitude — enables weather overlay variables and daylight scheduling")
    longitude: Optional[float] = Field(default=None, ge=-180, le=180, description="Location longitude")
    daylight_only: bool = Field(default=False, description="Capture only between sunrise and sunset (requires a location)")
    stale_alert_minutes: int = Field(default=0, ge=0, le=10080, description="Notify when an active job hasn't captured for this many minutes (0 = off)")
    auto_build_encoder: str = Field(default="auto", pattern=r"^(auto|libx264|h264_nvenc|h264_qsv|h264_vaapi|h264_v4l2m2m)$", description="Video encoder; 'auto' picks the best available hardware encoder")
    auto_build_target_seconds: int = Field(default=0, ge=0, le=86400, description="Target auto-build video length in seconds (0 = use the FPS setting)")
    storage_quota_mb: int = Field(default=0, ge=0, le=10_000_000, description="Delete oldest snapshots when a job exceeds this many MB (0 = unlimited)")
    youtube_upload_enabled: bool = Field(default=False, description="Upload each completed auto-build to YouTube")
    youtube_title_template: Optional[str] = Field(None, description="YouTube title template (empty uses the default)")
    youtube_description_template: Optional[str] = Field(None, description="YouTube description template (empty uses the default)")
    youtube_tags: str = Field(default="", description="Comma-separated YouTube tags")
    youtube_category_id: str = Field(default="22", pattern=r"^\d{1,3}$", description="YouTube category ID")
    youtube_privacy_status: str = Field(default="unlisted", pattern=r"^(public|unlisted|private)$")
    youtube_playlist_id: Optional[str] = Field(None, max_length=64, description="Playlist to add uploaded videos to")
    youtube_made_for_kids: bool = Field(default=False)
    youtube_upload_thumbnail: bool = Field(default=True, description="Upload the video thumbnail as the YouTube thumbnail")
    source_width: Optional[int] = None
    source_height: Optional[int] = None
    tag_ids: Optional[List[int]] = None
    
    @field_validator('youtube_title_template')
    @classmethod
    def check_youtube_title_template(cls, v):
        from .helpers.youtube_templates import validate_youtube_template
        err = validate_youtube_template(v, "YouTube title", 100, allow_empty=True)
        if err:
            raise ValueError(err)
        return v

    @field_validator('youtube_description_template')
    @classmethod
    def check_youtube_description_template(cls, v):
        from .helpers.youtube_templates import validate_youtube_template
        err = validate_youtube_template(v, "YouTube description", 5000, allow_empty=True)
        if err:
            raise ValueError(err)
        return v

    @field_validator('youtube_playlist_id')
    @classmethod
    def check_youtube_playlist_id(cls, v):
        return (v.strip() if v else None) or None

    @field_validator('url')
    @classmethod
    def validate_url(cls, v):
        if not v.startswith(('http://', 'https://', 'rtsp://', 'rtsps://', '/dev/video')):
            raise ValueError("URL must start with http://, https://, rtsp://, rtsps://, or /dev/video")
        return v

    @field_validator('naming_pattern')
    @classmethod
    def check_naming_pattern(cls, v):
        if v is None:
            return v
        from .helpers.template_vars import validate_naming_pattern
        err = validate_naming_pattern(v)
        if err:
            raise ValueError(err)
        return v

    @field_validator('auto_build_time')
    @classmethod
    def check_auto_build_time(cls, v):
        return validate_time_of_day(v, "Auto-build time")
    
    @model_validator(mode='after')
    def validate_device_url(self):
        """Ensure /dev/video paths are only used with device stream type."""
        import re
        if self.url.startswith('/dev/video'):
            if self.stream_type != StreamType.DEVICE:
                raise ValueError("Device paths require stream_type 'device'")
            if not re.match(r'^/dev/video\d+$', self.url):
                raise ValueError("Device path must be /dev/videoN (e.g., /dev/video0)")
        elif self.stream_type == StreamType.DEVICE:
            raise ValueError("Device stream type requires a /dev/video* path")
        return self

    @model_validator(mode='after')
    def validate_youtube_url(self):
        """Keep YouTube URLs paired with their own stream type."""
        from .helpers.url_helpers import is_youtube_url
        youtube_url = is_youtube_url(self.url)
        if self.stream_type == StreamType.YOUTUBE and not youtube_url:
            raise ValueError("YouTube stream type requires a youtube.com or youtu.be URL")
        if self.stream_type != StreamType.YOUTUBE and youtube_url:
            raise ValueError("YouTube URLs require stream_type 'youtube'")
        return self
    
    @model_validator(mode='after')
    def validate_dates(self):
        if self.end_datetime:
            # End date must be after start date
            if self.end_datetime <= self.start_datetime:
                raise ValueError("End date must be after start date")
            
            # End date must be at least start + interval
            min_end = self.start_datetime + timedelta(seconds=self.interval_seconds)
            if self.end_datetime < min_end:
                raise ValueError(f"End date must be at least {self.interval_seconds} seconds after start date")
            
            # End date must be in the future
            from .utils import get_now
            now = get_now()
            if self.end_datetime < now:
                raise ValueError("End date must be in the future")
        
        # Validate time window
        if self.time_window_enabled:
            if not self.time_window_start or not self.time_window_end:
                raise ValueError("Time window start and end times are required when time window is enabled")
            
            # Validate time format (HH:MM)
            import re
            time_pattern = re.compile(r'^([01]?[0-9]|2[0-3]):[0-5][0-9]$')
            if not time_pattern.match(self.time_window_start):
                raise ValueError("Time window start must be in HH:MM format (e.g., '08:00')")
            if not time_pattern.match(self.time_window_end):
                raise ValueError("Time window end must be in HH:MM format (e.g., '20:00')")
        
        return self


class JobUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    url: Optional[str] = Field(None, max_length=2048)
    stream_type: Optional[StreamType] = None
    source_mode: Optional[str] = Field(None, pattern=r"^(auto|stream|image)$",
                                      description="HTTP source kind: 'auto', 'stream' or 'image'")
    start_datetime: Optional[datetime] = None
    end_datetime: Optional[datetime] = None
    interval_seconds: Optional[float] = Field(None, ge=0.1)
    framerate: Optional[int] = Field(None, gt=0)
    status: Optional[JobStatus] = None
    time_window_enabled: Optional[bool] = None
    time_window_start: Optional[str] = None
    time_window_end: Optional[str] = None
    warning_threshold: Optional[int] = Field(None, ge=1, le=50)
    auto_build_enabled: Optional[bool] = None
    auto_build_interval_hours: Optional[int] = Field(None, ge=1, le=8760)
    auto_build_time: Optional[str] = None
    auto_build_fps: Optional[int] = Field(None, gt=0)
    auto_build_quality: Optional[str] = Field(None, pattern=r"^(low|medium|high|maximum)$")
    auto_build_resolution: Optional[str] = Field(None, pattern=r"^(native|\d+x\d+)$")
    auto_build_text_overlay: Optional[str] = None  # JSON string of TextOverlayConfig
    capture_quality: Optional[str] = Field(None, pattern=r"^(maximum|high|medium|low)$")
    capture_resolution: Optional[str] = Field(None, pattern=r"^(native|\d+x\d+)$")
    retention_days: Optional[int] = Field(None, ge=0, le=3650)
    dashboard_enabled: Optional[bool] = Field(None, description="Pin this job's latest snapshot to the dashboard (max 3 jobs)")
    snapshot_public: Optional[bool] = Field(None, description="Serve this job's /<slug> snapshot URL without requiring an API key")
    latitude: Optional[float] = Field(None, ge=-90, le=90)
    longitude: Optional[float] = Field(None, ge=-180, le=180)
    daylight_only: Optional[bool] = None
    stale_alert_minutes: Optional[int] = Field(None, ge=0, le=10080)
    auto_build_encoder: Optional[str] = Field(None, pattern=r"^(auto|libx264|h264_nvenc|h264_qsv|h264_vaapi|h264_v4l2m2m)$")
    auto_build_target_seconds: Optional[int] = Field(None, ge=0, le=86400)
    storage_quota_mb: Optional[int] = Field(None, ge=0, le=10_000_000)
    youtube_upload_enabled: Optional[bool] = None
    youtube_title_template: Optional[str] = None
    youtube_description_template: Optional[str] = None
    youtube_tags: Optional[str] = None
    youtube_category_id: Optional[str] = Field(None, pattern=r"^\d{1,3}$")
    youtube_privacy_status: Optional[str] = Field(None, pattern=r"^(public|unlisted|private)$")
    youtube_playlist_id: Optional[str] = Field(None, max_length=64)
    youtube_made_for_kids: Optional[bool] = None
    youtube_upload_thumbnail: Optional[bool] = None
    tag_ids: Optional[List[int]] = None

    @field_validator('url')
    @classmethod
    def validate_url(cls, v):
        if v is not None and not v.startswith(('http://', 'https://', 'rtsp://', 'rtsps://', '/dev/video')):
            raise ValueError("URL must start with http://, https://, rtsp://, rtsps://, or /dev/video")
        return v

    @field_validator('youtube_title_template')
    @classmethod
    def check_youtube_title_template(cls, v):
        from .helpers.youtube_templates import validate_youtube_template
        err = validate_youtube_template(v, "YouTube title", 100, allow_empty=True)
        if err:
            raise ValueError(err)
        return v

    @field_validator('youtube_description_template')
    @classmethod
    def check_youtube_description_template(cls, v):
        from .helpers.youtube_templates import validate_youtube_template
        err = validate_youtube_template(v, "YouTube description", 5000, allow_empty=True)
        if err:
            raise ValueError(err)
        return v

    @field_validator('youtube_playlist_id')
    @classmethod
    def check_youtube_playlist_id(cls, v):
        return (v.strip() if v else None) or None

    @field_validator('auto_build_time')
    @classmethod
    def check_auto_build_time(cls, v):
        return validate_time_of_day(v, "Auto-build time")

    @model_validator(mode='after')
    def validate_device_url(self):
        """Ensure /dev/video paths are only used with device stream type on partial updates."""
        import re
        if self.url is not None and self.url.startswith('/dev/video'):
            if self.stream_type is not None and self.stream_type != StreamType.DEVICE:
                raise ValueError("Device paths require stream_type 'device'")
            if not re.match(r'^/dev/video\d+$', self.url):
                raise ValueError("Device path must be /dev/videoN (e.g., /dev/video0)")
        elif self.stream_type == StreamType.DEVICE and self.url is not None:
            if not self.url.startswith('/dev/video'):
                raise ValueError("Device stream type requires a /dev/video* path")
        return self

    @model_validator(mode='after')
    def validate_youtube_url(self):
        """Reject contradictory YouTube fields on partial updates.

        When only one side is supplied the router validates the combination
        against the job's current row, since the model cannot see it here.
        """
        from .helpers.url_helpers import is_youtube_url
        if self.url is not None:
            youtube_url = is_youtube_url(self.url)
            if self.stream_type is not None:
                if self.stream_type == StreamType.YOUTUBE and not youtube_url:
                    raise ValueError("YouTube stream type requires a youtube.com or youtu.be URL")
                if self.stream_type != StreamType.YOUTUBE and youtube_url:
                    raise ValueError("YouTube URLs require stream_type 'youtube'")
        return self


class TagBrief(BaseModel):
    id: int
    name: str
    color: str


class JobResponse(BaseModel):
    id: int
    name: str
    url: str
    stream_type: str
    source_mode: str = "auto"
    detected_source_mode: Optional[str] = None
    start_datetime: str
    end_datetime: Optional[str]
    interval_seconds: float
    framerate: int
    status: str
    capture_path: str
    naming_pattern: str
    capture_count: int
    video_count: int = 0
    warning_message: Optional[str] = None
    storage_size: int
    time_window_enabled: int = 0  # SQLite returns as int
    time_window_start: Optional[str] = None
    time_window_end: Optional[str] = None
    warning_threshold: int = 3
    auto_build_enabled: int = 0
    auto_build_interval_hours: int = 168
    auto_build_time: Optional[str] = None
    auto_build_fps: int = 30
    auto_build_quality: str = "medium"
    auto_build_resolution: str = "1920x1080"
    auto_build_text_overlay: Optional[str] = None
    capture_quality: str = "maximum"
    capture_resolution: str = "native"
    retention_days: int = 0
    dashboard_enabled: int = 0  # SQLite returns as int
    dashboard_order: int = 0
    snapshot_public: int = 0
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    daylight_only: int = 0
    stale_alert_minutes: int = 0
    auto_build_encoder: str = "auto"
    auto_build_target_seconds: int = 0
    storage_quota_mb: int = 0
    youtube_upload_enabled: int = 0
    youtube_title_template: Optional[str] = None
    youtube_description_template: Optional[str] = None
    youtube_tags: str = ""
    youtube_category_id: str = "22"
    youtube_privacy_status: str = "unlisted"
    youtube_playlist_id: Optional[str] = None
    youtube_made_for_kids: int = 0
    youtube_upload_thumbnail: int = 1
    slug: str = ""
    source_width: Optional[int] = None
    source_height: Optional[int] = None
    last_auto_build_at: Optional[str] = None
    auto_build_in_progress: int = 0
    next_scheduled_capture_at: Optional[str] = None
    next_capture_at: Optional[str] = None
    next_auto_build_at: Optional[str] = None
    latest_capture: Optional[Dict[str, Any]] = None
    tags: List[TagBrief] = []
    created_at: str
    updated_at: str


class DashboardJobResponse(BaseModel):
    """A job pinned to the dashboard, with the identity of its latest snapshot.

    Only the newest capture's id/timestamp are included — that's all the
    dashboard needs to decide whether to swap in a freshly-fetched image.
    """
    id: int
    name: str
    slug: str
    status: str
    capture_id: Optional[int] = None
    captured_at: Optional[str] = None


class WallJobResponse(BaseModel):
    """A job as shown on the camera wall, with its latest snapshot identity.

    Unlike the dashboard listing this is not limited to pinned jobs: the wall
    shows every job and lets the browser choose which cameras to display.
    """
    id: int
    name: str
    slug: str
    status: str
    capture_id: Optional[int] = None
    captured_at: Optional[str] = None


class WallTileRect(BaseModel):
    """Normalized (0..1) rectangle of one tile on the custom wall canvas."""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)


class WallLayout(BaseModel):
    """Saved wall layout: automatic or custom normalized tile rectangles."""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    mode: Literal['auto', 'custom'] = 'auto'
    aspect: Optional[float] = Field(default=None, gt=0, le=1000)
    rects: Dict[int, WallTileRect] = Field(default_factory=dict)

    @field_validator('rects')
    @classmethod
    def validate_rects(cls, value):
        if len(value) > 500:
            raise ValueError('Too many wall tiles')
        for job_id, rect in value.items():
            if job_id <= 0:
                raise ValueError('Wall tile job ids must be positive')
            if rect.x + rect.w > 1 + 1e-6 or rect.y + rect.h > 1 + 1e-6:
                raise ValueError('Wall tile rectangle exceeds the canvas')
        return value

    @model_validator(mode='after')
    def validate_custom_layout(self):
        if self.mode == 'custom' and self.aspect is None:
            raise ValueError('Custom wall layouts need an aspect ratio')
        return self


class WallOptions(BaseModel):
    """Per-user display options for the camera wall."""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    showLabels: bool = True
    snapGrid: bool = True
    refreshSeconds: int = 5
    gap: int = 4

    @field_validator('refreshSeconds')
    @classmethod
    def validate_refresh_seconds(cls, value):
        if value not in (5, 10, 15, 30, 60):
            raise ValueError('refreshSeconds must be one of 5, 10, 15, 30 or 60')
        return value

    @field_validator('gap')
    @classmethod
    def validate_gap(cls, value):
        if value not in (0, 2, 4, 8, 12, 16):
            raise ValueError('gap must be one of 0, 2, 4, 8, 12 or 16')
        return value


class WallPreferencesPayload(BaseModel):
    """Everything the wall remembers for one user account."""
    model_config = ConfigDict(extra='forbid')
    layout: WallLayout = Field(default_factory=WallLayout)
    options: WallOptions = Field(default_factory=WallOptions)
    selection: Optional[List[int]] = None

    @field_validator('selection')
    @classmethod
    def validate_selection(cls, value):
        if value is None:
            return None
        if len(value) > 500:
            raise ValueError('Too many selected wall cameras')
        result = []
        seen = set()
        for job_id in value:
            if job_id <= 0:
                raise ValueError('Selected wall job ids must be positive')
            if job_id not in seen:
                seen.add(job_id)
                result.append(job_id)
        return result


class WallPreferencesResponse(WallPreferencesPayload):
    """Saved wall preferences plus when they were last written."""
    updated_at: Optional[str] = None


class CaptureResponse(BaseModel):
    id: int
    job_id: int
    job_name: Optional[str] = None
    file_path: str
    file_size: int
    captured_at: str
    is_favorite: bool = False
    thumbnail_path: Optional[str] = None
    has_thumbnail: bool = False
    tags: List[TagBrief] = []


class CaptureListResponse(BaseModel):
    captures: List[CaptureResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


class CaptureDeleteRequest(BaseModel):
    capture_ids: List[int]


class TextOverlayConfig(BaseModel):
    enabled: bool = False
    text: str = ""
    font: str = "DejaVu Sans"
    font_size: float = Field(default=5, ge=0.1, le=20, description="Font size as percentage of image height (decimals allowed)")
    bold: bool = False
    color: str = Field(default="#FFFFFF", pattern=r"^#[0-9a-fA-F]{6}$")
    color_opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    position: str = Field(default="bottom-left", pattern=r"^(top-left|top-center|top-right|middle-left|middle-center|middle-right|bottom-left|bottom-center|bottom-right)$")
    background: bool = True
    background_color: str = Field(default="#000000", pattern=r"^#[0-9a-fA-F]{6}$")
    background_opacity: float = Field(default=0.5, ge=0.0, le=1.0)
    # v2 overlay shape: free-positioned text elements and a watermark block.
    # Kept as loose dicts so the editor can evolve without breaking old builds.
    texts: Optional[List[Dict[str, Any]]] = None
    watermark: Optional[Dict[str, Any]] = None


class VideoCreate(BaseModel):
    job_id: int
    name: str
    resolution: str = Field(default="native", pattern=r"^(native|\d+x\d+)$")
    framerate: int = Field(default=30, gt=0)
    quality: str = Field(default="high", pattern=r"^(low|medium|high|maximum)$")
    start_capture_id: Optional[int] = None
    end_capture_id: Optional[int] = None
    start_time: Optional[str] = None  # ISO datetime string
    end_time: Optional[str] = None  # ISO datetime string
    text_overlay: Optional[TextOverlayConfig] = None
    encoder: str = Field(default="auto", pattern=r"^(auto|libx264|h264_nvenc|h264_qsv|h264_vaapi|h264_v4l2m2m)$", description="Video encoder; 'auto' picks the best available hardware encoder")
    tag_ids: Optional[List[int]] = None


class VideoEditRequest(BaseModel):
    """Trim and/or retime one completed timelapse into a new video."""
    name: str = Field(..., min_length=1, max_length=200)
    start_seconds: float = Field(default=0.0, ge=0, description="Range start in seconds")
    end_seconds: Optional[float] = Field(default=None, gt=0, description="Range end in seconds (default: end of video)")
    speed: float = Field(default=1.0, ge=0.25, le=8.0, description="Playback speed multiplier")
    quality: str = Field(default="high", pattern=r"^(low|medium|high|maximum)$")
    encoder: str = Field(default="auto", pattern=r"^(auto|libx264|h264_nvenc|h264_qsv|h264_vaapi|h264_v4l2m2m)$")
    delete_source: bool = Field(default=False, description="Delete the source timelapse after a successful edit")
    tag_ids: Optional[List[int]] = None


class VideoMergeRequest(BaseModel):
    """Join several completed timelapses into one, in the given order."""
    video_ids: List[int] = Field(..., min_length=2, description="Source video IDs in playback order")
    name: str = Field(..., min_length=1, max_length=200)
    resolution: Optional[str] = Field(default=None, pattern=r"^\d+x\d+$", description="Output WxH (default: first video's size)")
    framerate: Optional[int] = Field(default=None, gt=0, le=240, description="Output FPS (default: first video's FPS)")
    quality: str = Field(default="high", pattern=r"^(low|medium|high|maximum)$")
    encoder: str = Field(default="auto", pattern=r"^(auto|libx264|h264_nvenc|h264_qsv|h264_vaapi|h264_v4l2m2m)$")
    delete_sources: bool = Field(default=False, description="Delete the source timelapses after a successful merge")
    tag_ids: Optional[List[int]] = None


class BuildEstimateRequest(BaseModel):
    """Inputs for estimating how long a manual video build will take."""
    job_id: int
    start_capture_id: Optional[int] = None
    end_capture_id: Optional[int] = None
    start_time: Optional[str] = None  # ISO datetime string
    end_time: Optional[str] = None  # ISO datetime string
    quality: str = Field(default="high", pattern=r"^(low|medium|high|maximum)$")
    encoder: str = Field(default="auto", pattern=r"^(auto|libx264|h264_nvenc|h264_qsv|h264_vaapi|h264_v4l2m2m)$")
    text_overlay: Optional[TextOverlayConfig] = None


class BuildEstimateResponse(BaseModel):
    frames: int
    variants: int
    estimated_seconds: float
    resolution: str
    encoder: str
    calibrated: bool
    samples: int


class VideoResponse(BaseModel):
    id: int
    job_id: Optional[int] = None
    job_name: Optional[str] = None
    name: str
    file_path: str
    file_size: int
    resolution: str
    framerate: int
    quality: str
    start_capture_id: Optional[int]
    end_capture_id: Optional[int]
    start_time: Optional[str]
    end_time: Optional[str]
    total_frames: int
    duration_seconds: float
    status: str
    progress: float
    created_at: str
    completed_at: Optional[str]
    thumbnail_path: Optional[str] = None
    build_source: str = "manual"
    is_favorite: bool = False
    text_overlay: Optional[str] = None
    encoder: Optional[str] = None
    youtube_upload_status: Optional[str] = None
    youtube_video_id: Optional[str] = None
    youtube_upload_error: Optional[str] = None
    youtube_uploaded_at: Optional[str] = None
    tags: List[TagBrief] = []


class YoutubeUploadRequest(BaseModel):
    """Optional per-video YouTube metadata for a manual upload.

    Every field is optional; omitted fields fall back to the job's auto-upload
    configuration and then to the global defaults.
    """
    title: Optional[str] = Field(None, max_length=100)
    description: Optional[str] = Field(None, max_length=5000)
    privacy_status: Optional[str] = Field(None, pattern=r"^(public|unlisted|private)$")
    category_id: Optional[str] = Field(None, max_length=10)
    tags: Optional[str] = Field(None, max_length=1000)
    playlist_id: Optional[str] = Field(None, max_length=100)
    made_for_kids: Optional[bool] = None
    upload_thumbnail: Optional[bool] = None


class YoutubeUploadSettings(BaseModel):
    """Resolved (prefilled) YouTube metadata shown before a manual upload."""
    configured: bool = False
    job_auto_upload: bool = False
    title: str = ""
    description: str = ""
    privacy_status: str = "unlisted"
    category_id: str = "22"
    tags: str = ""
    playlist_id: str = ""
    made_for_kids: bool = False
    upload_thumbnail: bool = True


class TestUrlRequest(BaseModel):
    # Sent as a JSON request body (not query params) so the stream URL —
    # which may embed RTSP credentials (rtsp://user:pass@host/...) — never
    # lands in the URL/query string, and therefore never lands in access
    # logs or any URL-logging middleware/proxy in front of the app.
    url: str
    stream_type: Optional[str] = Field(None, pattern=r"^(http|rtsp|device|youtube)$")
    quality: str = Field('maximum', pattern=r"^(maximum|high|medium|low)$")
    resolution: str = Field('native', pattern=r"^(native|\d+x\d+)$")


class TestUrlResponse(BaseModel):
    success: bool
    message: str
    image_data: Optional[str] = None  # Base64 encoded image
    image_size: Optional[int] = None
    source_width: Optional[int] = None
    source_height: Optional[int] = None
    # For HTTP sources: whether the URL looks like a periodically-updated
    # static image or a live stream (MJPEG/video). None when unknown or N/A.
    source_mode: Optional[str] = None


class DeviceInfo(BaseModel):
    path: str
    name: str
    driver: str = "v4l2"


class DurationCalculation(BaseModel):
    fps: int
    duration_seconds: float
    duration_formatted: str


class DurationEstimate(BaseModel):
    captures: int
    calculations: List[DurationCalculation]


class MaintenanceResult(BaseModel):
    job_id: int
    job_name: str
    total_captures: int
    missing_files: List[Dict[str, Any]]
    missing_count: int
    orphaned_files: List[Dict[str, Any]]
    orphaned_count: int
    existing_count: int
    total_size_recovered: int


class MaintenanceCleanup(BaseModel):
    capture_ids: List[int]


class MaintenanceImport(BaseModel):
    orphaned_files: List[Dict[str, Any]]


