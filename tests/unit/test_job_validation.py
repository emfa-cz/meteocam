"""Job/video payload validation: capture interval bounds and native output."""
import pytest
from pydantic import ValidationError

from backend.models import JobCreate, VideoCreate

BASE_JOB = dict(
    name="Test Job",
    url="http://example.invalid/stream.jpg",
    stream_type="http",
    start_datetime="2026-01-01T00:00:00+00:00",
)


def test_interval_accepts_sub_second_values():
    job = JobCreate(**BASE_JOB, interval_seconds=0.1)
    assert job.interval_seconds == 0.1


def test_interval_rejects_below_minimum():
    with pytest.raises(ValidationError):
        JobCreate(**BASE_JOB, interval_seconds=0.05)


def test_interval_rejects_zero():
    with pytest.raises(ValidationError):
        JobCreate(**BASE_JOB, interval_seconds=0)


def test_video_build_defaults_to_native_resolution():
    video = VideoCreate(job_id=1, name="Build")
    assert video.resolution == "native"
    assert VideoCreate(job_id=1, name="Build", resolution="1280x720").resolution == "1280x720"


def test_video_build_rejects_malformed_resolution():
    with pytest.raises(ValidationError):
        VideoCreate(job_id=1, name="Build", resolution="wide")


def test_job_accepts_native_auto_build_resolution():
    job = JobCreate(**BASE_JOB, interval_seconds=60, auto_build_resolution="native")
    assert job.auto_build_resolution == "native"
