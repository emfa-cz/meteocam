"""YouTube live-stream sources: URL detection, validation and resolution."""
import subprocess

import pytest
from PIL import Image
from pydantic import ValidationError

from backend import config
from backend.database import get_db, dict_from_row
from backend.helpers.url_helpers import is_youtube_url
from backend.models import JobCreate, JobUpdate
from backend.services import image_capture, youtube

BASE = dict(
    name="YouTube Cam",
    url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    stream_type="youtube",
    start_datetime="2026-01-01T00:00:00+00:00",
    interval_seconds=60,
)


class TestYouTubeUrlDetection:
    @pytest.mark.parametrize("url", [
        "https://www.youtube.com/watch?v=abc123",
        "https://youtube.com/live/abc123",
        "https://m.youtube.com/watch?v=abc123",
        "https://youtu.be/abc123",
        "https://www.youtube.com/embed/abc123",
        "https://www.youtube-nocookie.com/embed/abc123",
    ])
    def test_accepts_youtube_urls(self, url):
        assert is_youtube_url(url) is True

    @pytest.mark.parametrize("url", [
        "https://example.com/watch?v=abc123",
        "rtsp://camera.local/stream",
        "http://youtube.com.evil.example/watch?v=abc123",
        "https://notyoutube.com/watch?v=abc123",
        "",
        None,
    ])
    def test_rejects_non_youtube_urls(self, url):
        assert is_youtube_url(url) is False


class TestJobValidation:
    def test_accepts_youtube_stream_type(self):
        job = JobCreate(**BASE)
        assert job.stream_type.value == "youtube"

    def test_rejects_youtube_url_with_http_stream_type(self):
        with pytest.raises(ValidationError, match="YouTube URLs require"):
            JobCreate(**{**BASE, "stream_type": "http"})

    def test_rejects_youtube_type_with_non_youtube_url(self):
        with pytest.raises(ValidationError, match="requires a youtube.com or youtu.be URL"):
            JobCreate(**{**BASE, "url": "http://example.invalid/stream.jpg"})

    def test_partial_update_rejects_contradictory_pair(self):
        with pytest.raises(ValidationError, match="YouTube URLs require"):
            JobUpdate(url="https://youtu.be/abc123", stream_type="http")


class _Completed:
    def __init__(self, returncode=0, stdout=b"", stderr=b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class TestResolveYoutubeStreamUrl:
    def test_returns_first_resolved_url(self, monkeypatch):
        seen = {}

        def fake_run(cmd, **kwargs):
            seen["cmd"] = cmd
            return _Completed(stdout=b"https://cdn.example/live.m3u8\nhttps://cdn.example/audio\n")

        monkeypatch.setattr(youtube.subprocess, "run", fake_run)
        assert youtube.resolve_youtube_stream_url(BASE["url"]) == "https://cdn.example/live.m3u8"
        assert "-g" in seen["cmd"]
        assert "--no-playlist" in seen["cmd"]
        assert seen["cmd"][-1] == BASE["url"]

    def test_raises_friendly_error_on_ytdlp_failure(self, monkeypatch):
        def fake_run(cmd, **kwargs):
            return _Completed(returncode=1, stderr=b"WARNING: something\nERROR: [youtube] abc: Video unavailable\n")

        monkeypatch.setattr(youtube.subprocess, "run", fake_run)
        with pytest.raises(youtube.YouTubeResolveError, match="Video unavailable"):
            youtube.resolve_youtube_stream_url(BASE["url"])

    def test_raises_on_timeout(self, monkeypatch):
        def fake_run(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd, config.YOUTUBE_RESOLVE_TIMEOUT)

        monkeypatch.setattr(youtube.subprocess, "run", fake_run)
        with pytest.raises(youtube.YouTubeResolveError, match="timed out"):
            youtube.resolve_youtube_stream_url(BASE["url"])

    def test_raises_when_no_url_is_printed(self, monkeypatch):
        monkeypatch.setattr(youtube.subprocess, "run", lambda *a, **k: _Completed())
        with pytest.raises(youtube.YouTubeResolveError, match="no playable stream URL"):
            youtube.resolve_youtube_stream_url(BASE["url"])


class TestYouTubeCapture:
    def test_captures_resolved_url_through_http_path(self, monkeypatch):
        seen = {}

        def fake_resolve(url):
            seen["resolved_from"] = url
            return "https://cdn.example/live.m3u8"

        def fake_capture(url, output_path, quality, resolution):
            seen["captured"] = (url, output_path, quality, resolution)
            return True, None

        monkeypatch.setattr(youtube, "resolve_youtube_stream_url", fake_resolve)
        monkeypatch.setattr(image_capture, "_capture_http", fake_capture)

        ok, err = image_capture._capture_youtube(BASE["url"], "out.jpg", "high", "1280x720")

        assert ok is True and err is None
        assert seen["resolved_from"] == BASE["url"]
        assert seen["captured"] == ("https://cdn.example/live.m3u8", "out.jpg", "high", "1280x720")

    def test_resolution_failure_is_reported_as_youtube_error(self, monkeypatch):
        def fail(url):
            raise youtube.YouTubeResolveError("stream is offline")

        monkeypatch.setattr(youtube, "resolve_youtube_stream_url", fail)
        ok, err = image_capture._capture_youtube(BASE["url"], "out.jpg")

        assert ok is False
        assert err == "YouTube Error: stream is offline"

    def test_http_failure_label_is_rewritten(self, monkeypatch):
        monkeypatch.setattr(youtube, "resolve_youtube_stream_url", lambda url: "https://cdn.example/live.m3u8")
        monkeypatch.setattr(image_capture, "_capture_http",
                            lambda *a, **k: (False, "HTTP Error: Stream unreachable or invalid"))

        ok, err = image_capture._capture_youtube(BASE["url"], "out.jpg")

        assert ok is False
        assert err == "YouTube Error: Stream unreachable or invalid"


class TestYouTubeCaptureDispatch:
    def test_capture_image_routes_youtube_jobs_to_resolver(
            self, isolated_db, captures_base, monkeypatch):
        """The capture pipeline must pick the YouTube branch, not HTTP."""
        called = {}

        def fake_capture(url, output_path, quality, resolution):
            called["url"] = url
            Image.new("RGB", (32, 24), (10, 20, 30)).save(output_path, format="JPEG")
            return True, None

        monkeypatch.setattr(image_capture, "_capture_youtube", fake_capture)

        now = '2026-01-01T00:00:00+00:00'
        with get_db() as conn:
            conn.execute(
                """INSERT INTO jobs (
                       name, url, stream_type, start_datetime, interval_seconds,
                       framerate, capture_path, naming_pattern, source_width,
                       source_height, created_at, updated_at
                   ) VALUES (?, ?, 'youtube', ?, 60, 1, '1_YT',
                             '{job_name}_{count}_{timestamp}', 32, 24, ?, ?)""",
                ("YT Cam", BASE["url"], now, now, now),
            )
            job_id = conn.execute("SELECT id FROM jobs ORDER BY id DESC LIMIT 1").fetchone()["id"]
        with get_db() as conn:
            job = dict_from_row(conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

        success, err, captured = image_capture.capture_image(job)

        assert success is True and captured is True and err is None
        assert called["url"] == BASE["url"]
        with get_db() as conn:
            assert conn.execute(
                "SELECT COUNT(*) AS c FROM captures WHERE job_id = ?", (job_id,)
            ).fetchone()["c"] == 1


class TestTestUrlIntegration:
    def test_auto_detects_youtube_and_reports_resolution_error(self, monkeypatch):
        from backend.services import url_tester

        def fail(url):
            raise youtube.YouTubeResolveError("stream is offline")

        monkeypatch.setattr(youtube, "resolve_youtube_stream_url", fail)
        result = url_tester._test_stream_url_sync(BASE["url"])

        assert result.success is False
        assert result.message == "YouTube Error: stream is offline"

    def test_ffmpeg_receives_the_resolved_media_url(self, monkeypatch):
        from backend.services import url_tester

        seen = {}
        monkeypatch.setattr(youtube, "resolve_youtube_stream_url",
                            lambda url: "https://cdn.example/live.m3u8")
        monkeypatch.setattr(url_tester, "_probe_source_dimensions", lambda *a: (32, 24))

        def fake_run(cmd, **kwargs):
            seen["cmd"] = cmd
            Image.new("RGB", (32, 24)).save(cmd[-1], format="JPEG")
            return _Completed(returncode=0)

        monkeypatch.setattr(url_tester.subprocess, "run", fake_run)
        result = url_tester._test_stream_url_sync(BASE["url"])

        assert result.success is True
        assert seen["cmd"][seen["cmd"].index("-i") + 1] == "https://cdn.example/live.m3u8"
        assert result.source_mode is None


