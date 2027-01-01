"""YouTube auto-upload: template rendering, metadata building and queueing.

The actual HTTP calls to Google/YouTube are always monkeypatched here — these
tests only assert Meteocam's own logic (token-free), never the network.
"""
import os

import pytest

from backend.database import get_db
from backend.helpers import youtube_templates
from backend.services import youtube_upload as yu

from conftest import insert_job


def _set_video(conn, job_id, *, name="Sky Cam_auto_20261124", file_path="1/v.mp4",
               status="completed", start="2026-11-24T00:00:00+00:00",
               end="2026-11-24T23:55:00+00:00"):
    cursor = conn.cursor()
    cursor.execute(
        """INSERT INTO processed_videos
           (job_id, job_name, name, file_path, file_size, resolution, framerate,
            quality, total_frames, duration_seconds, status, created_at, start_time, end_time)
           VALUES (?, 'Sky Cam', ?, ?, 1000, '1920x1080', 30, 'medium', 1600, 53.3, ?, ?, ?, ?)""",
        (job_id, name, file_path, status, "2026-11-25T00:05:00+00:00", start, end),
    )
    conn.commit()
    return cursor.lastrowid


# ---------------------------------------------------------------------------
# Template helpers
# ---------------------------------------------------------------------------

def test_validate_youtube_template():
    assert youtube_templates.validate_youtube_template(
        "{job_name} - {capture_date}", "Title", 100) is None
    assert youtube_templates.validate_youtube_template("", "Title", 100, allow_empty=True) is None
    assert "must not be empty" in youtube_templates.validate_youtube_template("", "Title", 100)
    assert "{nope}" in youtube_templates.validate_youtube_template("{nope}", "Title", 100)
    assert "Unmatched" in youtube_templates.validate_youtube_template("{job_name", "Title", 100)
    assert "fewer" in youtube_templates.validate_youtube_template("x" * 101, "Title", 100)


def test_capture_date_uses_capture_timestamps_not_render_time():
    job = {"name": "Sky Cam"}
    video = {
        "id": 7, "name": "Sky Cam_auto_20261124", "resolution": "1920x1080",
        "framerate": 30, "total_frames": 1600, "duration_seconds": 53.3,
        "start_time": "2026-11-24T00:00:00+00:00", "end_time": "2026-11-24T23:55:00+00:00",
        "created_at": "2026-11-25T00:05:00+00:00",
    }
    variables = youtube_templates.build_youtube_template_vars(job, video)
    assert variables["capture_date"] == "24.11.2026"
    assert variables["capture_date_compact"] == "20261124"
    assert variables["frames"] == "1600"
    assert variables["duration"] == "0:53"


def test_capture_date_range_shape():
    from datetime import datetime

    from backend.utils import get_local_timezone
    tz = get_local_timezone()
    base = {"name": "Sky Cam", "total_frames": 10, "duration_seconds": 1,
            "resolution": "native", "framerate": 1}
    job = {"name": "Sky Cam"}

    same_day = youtube_templates.build_youtube_template_vars(job, {
        **base,
        "start_time": datetime(2026, 11, 24, 0, 0, tzinfo=tz).isoformat(),
        "end_time": datetime(2026, 11, 24, 23, 55, tzinfo=tz).isoformat(),
    })
    assert same_day["capture_date"] == "24.11.2026"

    two_days = youtube_templates.build_youtube_template_vars(job, {
        **base,
        "start_time": datetime(2026, 11, 24, 0, 0, tzinfo=tz).isoformat(),
        "end_time": datetime(2026, 11, 25, 23, 0, tzinfo=tz).isoformat(),
    })
    assert two_days["capture_date"] == "24.11.2026 - 25.11.2026"
    assert two_days["capture_date_compact"] == "20261124-20261125"


def test_render_leaves_unknown_tokens_intact():
    rendered = youtube_templates.render_youtube_template(
        "{job_name} {mystery}", {"job_name": "Sky"})
    assert rendered == "Sky {mystery}"


def test_parse_tags_dedupes_and_limits():
    tags = yu._parse_tags("one, two, one,,\n  three  ")
    assert tags == ["one", "two", "three"]
    # The combined tags string is capped near YouTube's ~500 character limit.
    long = yu._parse_tags(",".join(["x" * 50 for _ in range(20)]))
    assert len(long) < 20


def test_build_metadata_uses_job_config(isolated_db, videos_base):
    with get_db() as conn:
        job_id = insert_job(conn)
        conn.execute(
            """UPDATE jobs SET youtube_upload_enabled = 1,
                   youtube_title_template = '{job_name} - {capture_date}',
                   youtube_description_template = '{frames} frames',
                   youtube_privacy_status = 'public', youtube_category_id = '28',
                   youtube_tags = 'timelapse, weather'
               WHERE id = ?""", (job_id,))
        video_id = _set_video(conn, job_id)
        job = dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())
        video = dict(conn.execute("SELECT * FROM processed_videos WHERE id = ?", (video_id,)).fetchone())

    metadata = yu._build_metadata(job, video)
    assert metadata["snippet"]["title"] == "Sky Cam - 24.11.2026"
    assert metadata["snippet"]["description"] == "1600 frames"
    assert metadata["snippet"]["categoryId"] == "28"
    assert metadata["snippet"]["tags"] == ["timelapse", "weather"]
    assert metadata["status"]["privacyStatus"] == "public"
    assert metadata["status"]["selfDeclaredMadeForKids"] is False


def test_build_metadata_defaults_when_templates_empty(isolated_db):
    with get_db() as conn:
        job_id = insert_job(conn)
        video_id = _set_video(conn, job_id)
        job = dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())
        video = dict(conn.execute("SELECT * FROM processed_videos WHERE id = ?", (video_id,)).fetchone())
    metadata = yu._build_metadata(job, video)
    assert metadata["snippet"]["title"] == "Sky Cam - 24.11.2026"
    assert metadata["snippet"]["description"].startswith("Timelapse of Sky Cam")
    assert metadata["status"]["privacyStatus"] == "unlisted"


def test_build_metadata_rejects_bad_privacy(isolated_db):
    with get_db() as conn:
        job_id = insert_job(conn)
        conn.execute("UPDATE jobs SET youtube_privacy_status = 'weird' WHERE id = ?", (job_id,))
        video_id = _set_video(conn, job_id)
        job = dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())
        video = dict(conn.execute("SELECT * FROM processed_videos WHERE id = ?", (video_id,)).fetchone())
    with pytest.raises(yu.YouTubeUploadError):
        yu._build_metadata(job, video)


# ---------------------------------------------------------------------------
# Credentials + queueing
# ---------------------------------------------------------------------------

def test_credentials_round_trip(isolated_db):
    assert yu.is_configured() is False
    yu.set_credentials("  cid  ", "secret", "refresh")
    credentials = yu.get_credentials()
    assert credentials == {"client_id": "cid", "client_secret": "secret", "refresh_token": "refresh"}
    assert yu.is_configured() is True


def test_enqueue_requires_completed_and_sets_pending(isolated_db, videos_base, monkeypatch):
    monkeypatch.setattr(yu, "_ensure_worker", lambda: None)
    # Draining leftovers keeps the assertion on the count deterministic.
    while not yu._upload_queue.empty():
        yu._upload_queue.get_nowait()

    with get_db() as conn:
        job_id = insert_job(conn)
        encoding_id = _set_video(conn, job_id, status="processing")
        queued_id = _set_video(conn, job_id, name="second", file_path="1/b.mp4")

    with pytest.raises(yu.YouTubeUploadError):
        yu.enqueue_upload(encoding_id)

    assert yu.enqueue_upload(queued_id) is True
    with get_db() as conn:
        row = conn.execute(
            "SELECT youtube_upload_status FROM processed_videos WHERE id = ?", (queued_id,)
        ).fetchone()
    assert row["youtube_upload_status"] == "pending"
    assert yu._upload_queue.qsize() == 1
    # Already queued: a second call is a no-op.
    assert yu.enqueue_upload(queued_id) is False


def test_resume_marks_interrupted_uploads_failed(isolated_db, videos_base, monkeypatch):
    monkeypatch.setattr(yu, "_ensure_worker", lambda: None)
    while not yu._upload_queue.empty():
        yu._upload_queue.get_nowait()
    with get_db() as conn:
        job_id = insert_job(conn)
        uploading_id = _set_video(conn, job_id, name="up", file_path="1/u.mp4")
        pending_id = _set_video(conn, job_id, name="pe", file_path="1/p.mp4")
        conn.execute("UPDATE processed_videos SET youtube_upload_status = 'uploading' WHERE id = ?", (uploading_id,))
        conn.execute("UPDATE processed_videos SET youtube_upload_status = 'pending' WHERE id = ?", (pending_id,))
    yu.resume_pending_uploads()
    with get_db() as conn:
        interrupted = conn.execute(
            "SELECT youtube_upload_status, youtube_upload_error FROM processed_videos WHERE id = ?",
            (uploading_id,)).fetchone()
    assert interrupted["youtube_upload_status"] == "failed"
    assert "restart" in interrupted["youtube_upload_error"]
    assert yu._upload_queue.qsize() == 1


def test_perform_upload_records_success(isolated_db, videos_base, monkeypatch):
    with get_db() as conn:
        job_id = insert_job(conn)
        conn.execute(
            "UPDATE jobs SET youtube_upload_enabled = 1, youtube_upload_thumbnail = 0 WHERE id = ?",
            (job_id,))
        video_id = _set_video(conn, job_id)
    # A real file must exist for the pre-upload existence check.
    video_dir = os.path.join(videos_base, "1")
    os.makedirs(video_dir, exist_ok=True)
    with open(os.path.join(video_dir, "v.mp4"), "wb") as handle:
        handle.write(b"not-a-real-video")

    monkeypatch.setattr(yu, "get_credentials", lambda: {
        "client_id": "c", "client_secret": "s", "refresh_token": "r"})
    monkeypatch.setattr(yu, "_get_access_token", lambda creds: "token")
    monkeypatch.setattr(yu, "_initiate_resumable_upload", lambda path, md, token: "https://upload/session")
    monkeypatch.setattr(yu, "_upload_file_chunks", lambda path, url: {"id": "YTID123"})
    monkeypatch.setattr(yu, "_add_to_playlist", lambda pid, vid, token: None)

    yu._perform_upload(video_id)

    with get_db() as conn:
        row = conn.execute(
            """SELECT youtube_upload_status, youtube_video_id, youtube_uploaded_at
               FROM processed_videos WHERE id = ?""", (video_id,)).fetchone()
    assert row["youtube_upload_status"] == "completed"
    assert row["youtube_video_id"] == "YTID123"
    assert row["youtube_uploaded_at"]


def test_perform_upload_records_failure(isolated_db, videos_base, monkeypatch):
    with get_db() as conn:
        job_id = insert_job(conn)
        video_id = _set_video(conn, job_id)

    monkeypatch.setattr(yu, "get_credentials", lambda: {
        "client_id": "c", "client_secret": "s", "refresh_token": "r"})
    monkeypatch.setattr(yu, "_get_access_token", lambda creds: "token")
    monkeypatch.setattr(
        yu, "_initiate_resumable_upload",
        lambda path, md, token: (_ for _ in ()).throw(yu.YouTubeUploadError("quota exceeded")))
    # The file must exist so we reach the upload step.
    video_dir = os.path.join(videos_base, "1")
    os.makedirs(video_dir, exist_ok=True)
    with open(os.path.join(video_dir, "v.mp4"), "wb") as handle:
        handle.write(b"x")

    yu._perform_upload(video_id)
    with get_db() as conn:
        row = conn.execute(
            "SELECT youtube_upload_status, youtube_upload_error FROM processed_videos WHERE id = ?",
            (video_id,)).fetchone()
    assert row["youtube_upload_status"] == "failed"
    assert "quota exceeded" in row["youtube_upload_error"]


def test_perform_upload_skips_already_uploaded(isolated_db, videos_base, monkeypatch):
    with get_db() as conn:
        job_id = insert_job(conn)
        video_id = _set_video(conn, job_id)
        conn.execute(
            "UPDATE processed_videos SET youtube_upload_status = 'completed', youtube_video_id = 'OLD' WHERE id = ?",
            (video_id,))

    def _fail(*args, **kwargs):
        raise AssertionError("should not re-upload a completed video")

    monkeypatch.setattr(yu, "_get_access_token", _fail)
    yu._perform_upload(video_id)
    with get_db() as conn:
        row = conn.execute(
            "SELECT youtube_video_id FROM processed_videos WHERE id = ?", (video_id,)).fetchone()
    assert row["youtube_video_id"] == "OLD"


def test_exchange_refresh_token_explains_401_invalid_client(monkeypatch):
    """A wrong/rotated client secret or foreign refresh token must be actionable."""
    body = b'{"error":"invalid_client","error_description":"The provided client secret is invalid."}'
    monkeypatch.setattr(yu, "_request", lambda *a, **k: (401, body, {}))
    with pytest.raises(yu.YouTubeUploadError) as exc:
        yu._exchange_refresh_token({
            "client_id": "cid", "client_secret": "bad", "refresh_token": "token"})
    message = str(exc.value)
    assert "Google rejected the OAuth client credentials (HTTP 401)" in message
    assert "The provided client secret is invalid." in message
    assert "Client secret" in message


def test_exchange_refresh_token_explains_unauthorized_client(monkeypatch):
    """A token generated with another client (e.g. raw OAuth Playground) is distinct."""
    body = b'{"error":"unauthorized_client","error_description":"Unauthorized"}'
    monkeypatch.setattr(yu, "_request", lambda *a, **k: (401, body, {}))
    with pytest.raises(yu.YouTubeUploadError) as exc:
        yu._exchange_refresh_token({
            "client_id": "cid", "client_secret": "secret", "refresh_token": "foreign"})
    message = str(exc.value)
    assert "Google rejected the refresh token for this OAuth client (HTTP 401)" in message
    assert "Generate a new refresh token" in message
    assert "Use your own OAuth credentials" in message


def test_exchange_refresh_token_explains_invalid_grant(monkeypatch):
    body = b'{"error":"invalid_grant","error_description":"Token has been expired or revoked."}'
    monkeypatch.setattr(yu, "_request", lambda *a, **k: (400, body, {}))
    with pytest.raises(yu.YouTubeUploadError) as exc:
        yu._exchange_refresh_token({
            "client_id": "cid", "client_secret": "secret", "refresh_token": "old"})
    message = str(exc.value)
    assert "invalid_grant" in message
    assert "expired, revoked" in message
    assert "7 days" in message and "Testing" in message


def test_exchange_refresh_token_returns_access_token(monkeypatch):
    body = b'{"access_token":"ya29.token","expires_in":3599}'
    captured = {}

    def fake_request(url, method="GET", data=None, headers=None, timeout=120):
        captured.update(url=url, method=method, data=data, headers=headers)
        return 200, body, {}

    monkeypatch.setattr(yu, "_request", fake_request)
    token, expires_in = yu._exchange_refresh_token({
        "client_id": "cid", "client_secret": "secret", "refresh_token": "refresh"})
    assert token == "ya29.token"
    assert expires_in == 3599
    assert captured["method"] == "POST"
    assert b"grant_type=refresh_token" in captured["data"]
    assert b"refresh_token=refresh" in captured["data"]


# ---------------------------------------------------------------------------
# Auto-builder integration
# ---------------------------------------------------------------------------

def _auto_build_job(conn, *, enabled):
    """A job with an interval-based auto-build whose window holds one capture."""
    from datetime import timedelta

    from backend.utils import get_now, to_iso
    job_id = insert_job(conn)
    now = get_now()
    conn.execute(
        """UPDATE jobs SET auto_build_enabled = 1, auto_build_time = NULL,
               auto_build_interval_hours = 24, auto_build_fps = 30,
               youtube_upload_enabled = ?, last_auto_build_at = ?
           WHERE id = ?""",
        (1 if enabled else 0, to_iso(now - timedelta(hours=2)), job_id))
    conn.execute(
        "INSERT INTO captures (job_id, file_path, file_size, captured_at) VALUES (?, 'a.jpg', 1, ?)",
        (job_id, to_iso(now - timedelta(hours=1))))
    return job_id


def test_auto_builder_enqueues_when_enabled(isolated_db, captures_base, videos_base, monkeypatch):
    """A successful auto-build with the toggle on queues the primary video."""
    from datetime import timedelta

    import backend.services.auto_builder as auto_builder
    import backend.services.youtube_upload as yu_module
    from backend.utils import get_now

    enqueued = []

    def fake_process(video_id, *args, **kwargs):
        with get_db() as conn:
            conn.execute("UPDATE processed_videos SET status = 'completed' WHERE id = ?", (video_id,))

    monkeypatch.setattr(auto_builder, "process_video", fake_process)
    # The imports happen inside _run_auto_build, so patch the module attributes.
    monkeypatch.setattr(yu_module, "enqueue_upload", lambda vid: enqueued.append(vid) or True)
    monkeypatch.setattr(yu_module, "is_configured", lambda: True)

    with get_db() as conn:
        job_id = _auto_build_job(conn, enabled=True)
        job = dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    auto_builder._run_auto_build(job, get_now())
    assert len(enqueued) == 1


def test_auto_builder_skips_upload_when_disabled(isolated_db, captures_base, videos_base, monkeypatch):
    import backend.services.auto_builder as auto_builder
    import backend.services.youtube_upload as yu_module
    from backend.utils import get_now

    enqueued = []
    monkeypatch.setattr(auto_builder, "process_video", lambda video_id, *a, **k: None)
    monkeypatch.setattr(yu_module, "enqueue_upload", lambda vid: enqueued.append(vid) or True)
    monkeypatch.setattr(yu_module, "is_configured", lambda: True)

    with get_db() as conn:
        job_id = _auto_build_job(conn, enabled=False)
        job = dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    auto_builder._run_auto_build(job, get_now())
    assert enqueued == []


def test_auto_builder_skips_upload_when_unconfigured(isolated_db, captures_base, videos_base, monkeypatch):
    import backend.services.auto_builder as auto_builder
    import backend.services.youtube_upload as yu_module
    from backend.utils import get_now

    enqueued = []

    def fake_process(video_id, *args, **kwargs):
        with get_db() as conn:
            conn.execute("UPDATE processed_videos SET status = 'completed' WHERE id = ?", (video_id,))

    monkeypatch.setattr(auto_builder, "process_video", fake_process)
    monkeypatch.setattr(yu_module, "enqueue_upload", lambda vid: enqueued.append(vid) or True)
    monkeypatch.setattr(yu_module, "is_configured", lambda: False)

    with get_db() as conn:
        job_id = _auto_build_job(conn, enabled=True)
        job = dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    auto_builder._run_auto_build(job, get_now())
    assert enqueued == []
