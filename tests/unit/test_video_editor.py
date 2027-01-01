"""Timelapse editing: trim / retime one video and merge several videos.

Covers the ffmpeg command builders, validation and record creation in the
API endpoints, and the background workers' success path (including optional
source deletion and the shared cancel registry).
"""
import asyncio
import os
import subprocess
import sys

import pytest
from fastapi import BackgroundTasks, HTTPException

sys.path.insert(0, "/app")

from backend import database  # noqa: E402
from backend.models import VideoEditRequest, VideoMergeRequest, VideoResponse  # noqa: E402
from backend.routers import videos as videos_router  # noqa: E402
from backend.routers.videos import edit_video, merge_videos  # noqa: E402
from backend.services import video_editor, video_processor  # noqa: E402

from conftest import insert_job  # noqa: E402


class _AlwaysReadySelector:
    """Portable selector stand-in for tests (see test_video_missing_inputs)."""

    def register(self, fileobj, events):
        self.fileobj = fileobj

    def select(self, timeout=None):
        return [(None, None)]

    def close(self):
        pass


@pytest.fixture
def portable_selector(monkeypatch):
    monkeypatch.setattr(
        video_editor.selectors, "DefaultSelector", _AlwaysReadySelector
    )


def _rel(*parts):
    return os.path.join(*parts)


def _write_file(base, relative, content=b"video-bytes"):
    absolute = os.path.join(base, relative)
    os.makedirs(os.path.dirname(absolute), exist_ok=True)
    with open(absolute, "wb") as handle:
        handle.write(content)
    return absolute, len(content)


def _seed_video(
    videos_base,
    job_id,
    *,
    name="Source",
    relative=None,
    content=b"video-bytes",
    status="completed",
    resolution="640x480",
    framerate=10,
    duration_seconds=12.0,
    build_source="manual",
):
    relative = relative or _rel("1_Test Job", "1_Source", "Source.mp4")
    absolute, size = _write_file(videos_base, relative, content)
    with database.get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO processed_videos (
                job_id, job_name, name, file_path, file_size, resolution,
                framerate, quality, total_frames, duration_seconds, status,
                progress, build_source, created_at, completed_at
            ) VALUES (?, 'Test Job', ?, ?, ?, ?, ?, 'high', 120, ?, ?, 100,
                      ?, '2026-01-01T00:00:00+00:00', '2026-01-01T00:01:00+00:00')
        """, (
            job_id, name, relative, size, resolution, framerate,
            duration_seconds, status, build_source,
        ))
        conn.commit()
        return cursor.lastrowid, absolute


def _patch_probe(monkeypatch, **overrides):
    info = {
        "duration": 12.0,
        "width": 640,
        "height": 480,
        "fps": 10.0,
        "frames": 120,
    }
    info.update(overrides)
    monkeypatch.setattr(
        videos_router, "probe_video", lambda path: dict(info)
    )
    return info


# ---------------------------------------------------------------------------
# Command builders
# ---------------------------------------------------------------------------

def test_build_edit_command_trims_and_retimes():
    cmd = video_editor.build_edit_command(
        "/in.mp4",
        "/out.mp4",
        start_seconds=2.5,
        end_seconds=7.5,
        speed=2.0,
        encoder_id="libx264",
        quality="medium",
        source_fps=30,
    )
    assert cmd[:2] == ["ffmpeg", "-loglevel"]
    assert cmd[cmd.index("-i") + 1] == "/in.mp4"
    assert cmd[cmd.index("-ss") + 1] == "2.5"
    assert cmd[cmd.index("-t") + 1] == "5"
    assert cmd[cmd.index("-vf") + 1] == "setpts=(PTS-STARTPTS)/2"
    assert cmd[cmd.index("-r") + 1] == "60"
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert cmd[cmd.index("-crf") + 1] == "23"
    assert cmd[cmd.index("-pix_fmt") + 1] == "yuv420p"
    assert "-an" in cmd
    assert cmd[-1] == "/out.mp4"


def test_build_edit_command_keeps_frames_when_speed_is_one():
    cmd = video_editor.build_edit_command(
        "/in.mp4",
        "/out.mp4",
        start_seconds=0,
        end_seconds=4,
        speed=1.0,
        encoder_id="libx264",
        quality="high",
        source_fps=30,
    )
    assert "-ss" not in cmd
    assert "-vf" not in cmd
    assert "-r" not in cmd
    assert cmd[cmd.index("-t") + 1] == "4"
    assert cmd[cmd.index("-crf") + 1] == "18"


def test_build_edit_command_uses_vaapi_upload_filter(monkeypatch):
    monkeypatch.setattr(video_editor.encoders_module, "extra_input_args", lambda enc: ["-vaapi_device", "/dev/dri/renderD128"])
    monkeypatch.setattr(video_editor.encoders_module, "append_video_filters", lambda enc, base: f"{base},format=nv12,hwupload" if base else "format=nv12,hwupload")
    cmd = video_editor.build_edit_command(
        "/in.mp4",
        "/out.mp4",
        start_seconds=1,
        end_seconds=3,
        speed=2.0,
        encoder_id="h264_vaapi",
        quality="high",
        source_fps=30,
    )
    assert cmd[cmd.index("-vaapi_device") + 1] == "/dev/dri/renderD128"
    assert cmd[cmd.index("-vf") + 1] == "setpts=(PTS-STARTPTS)/2,format=nv12,hwupload"
    assert "-pix_fmt" not in cmd


def test_build_merge_command_normalizes_every_input_and_concats():
    cmd = video_editor.build_merge_command(
        ["/a.mp4", "/b.mp4", "/c.mp4"],
        "/out.mp4",
        width=641,
        height=479,
        framerate=30,
        encoder_id="libx264",
        quality="high",
    )
    # Odd dimensions are rounded down to even sizes for h264.
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert graph.count("setpts=PTS-STARTPTS,scale=640:478:force_original_aspect_ratio=decrease") == 3
    assert graph.count("pad=640:478:(ow-iw)/2:(oh-ih)/2:color=black") == 3
    assert graph.count("setsar=1,fps=30,format=yuv420p") == 3
    assert "concat=n=3:v=1:a=0[cat]" in graph
    assert "[cat]null[outv]" in graph
    assert [cmd[i + 1] for i in range(len(cmd) - 1) if cmd[i] == "-i"] == [
        "/a.mp4", "/b.mp4", "/c.mp4"
    ]
    assert cmd[cmd.index("-map") + 1] == "[outv]"
    assert "-an" in cmd


def test_build_merge_command_requires_sources():
    with pytest.raises(ValueError):
        video_editor.build_merge_command(
            [], "/out.mp4", width=640, height=480, framerate=30,
            encoder_id="libx264", quality="high",
        )


# ---------------------------------------------------------------------------
# API endpoints
# ---------------------------------------------------------------------------

def test_edit_endpoint_creates_processing_record_and_task(isolated_db, videos_base, monkeypatch):
    with database.get_db() as conn:
        job_id = insert_job(conn)
    source_id, source_path = _seed_video(videos_base, job_id, duration_seconds=12.0)
    _patch_probe(monkeypatch)

    background = BackgroundTasks()
    result = asyncio.run(edit_video(
        source_id,
        VideoEditRequest(
            name="Short (clip)",
            start_seconds=2.0,
            end_seconds=7.0,
            speed=2.0,
            quality="medium",
            encoder="auto",
            delete_source=True,
            tag_ids=[],
        ),
        background,
    ))

    VideoResponse.model_validate(result)
    assert result["name"] == "Short (clip)"
    assert result["status"] == "processing"
    assert result["build_source"] == "edited"
    assert result["job_id"] == job_id
    assert result["job_name"] == "Test Job"
    expected_rel = _rel("1_Test Job", f"{result['id']}_Short clip", "Short clip.mp4")
    assert result["file_path"] == expected_rel
    assert os.path.isdir(os.path.join(videos_base, "1_Test Job", f"{result['id']}_Short clip"))

    assert len(background.tasks) == 1
    task = background.tasks[0]
    assert task.func is video_editor.process_video_edit
    kwargs = task.kwargs
    assert kwargs["video_id"] == result["id"]
    assert kwargs["source_video_id"] == source_id
    assert kwargs["source_path"] == source_path
    assert kwargs["start_seconds"] == 2.0
    assert kwargs["end_seconds"] == 7.0
    assert kwargs["speed"] == 2.0
    assert kwargs["quality"] == "medium"
    assert kwargs["delete_source"] is True


def test_edit_endpoint_rejects_invalid_ranges_and_unfinished_sources(isolated_db, videos_base, monkeypatch):
    with database.get_db() as conn:
        job_id = insert_job(conn)
    source_id, _ = _seed_video(videos_base, job_id, duration_seconds=12.0)
    _patch_probe(monkeypatch, duration=12.0)

    with pytest.raises(HTTPException) as end_exc:
        asyncio.run(edit_video(
            source_id,
            VideoEditRequest(name="Too long", start_seconds=0, end_seconds=20),
            BackgroundTasks(),
        ))
    assert end_exc.value.status_code == 400
    assert "exceeds" in end_exc.value.detail.lower()

    with pytest.raises(HTTPException):
        asyncio.run(edit_video(
            source_id,
            VideoEditRequest(name="Backwards", start_seconds=8, end_seconds=3),
            BackgroundTasks(),
        ))

    with pytest.raises(HTTPException):
        asyncio.run(edit_video(
            source_id,
            VideoEditRequest(name="Past end", start_seconds=12.0, end_seconds=12.0),
            BackgroundTasks(),
        ))

    with pytest.raises(HTTPException):
        asyncio.run(edit_video(
            source_id,
            VideoEditRequest(name="!!!", start_seconds=0, end_seconds=5),
            BackgroundTasks(),
        ))

    processing_id, _ = _seed_video(
        videos_base, job_id, name="Still building",
        relative=_rel("1_Test Job", "2_Still building", "Still building.mp4"),
        status="processing",
    )
    with pytest.raises(HTTPException) as status_exc:
        asyncio.run(edit_video(
            processing_id,
            VideoEditRequest(name="Nope", start_seconds=0, end_seconds=5),
            BackgroundTasks(),
        ))
    assert status_exc.value.status_code == 400


def test_edit_endpoint_reports_missing_source_file(isolated_db, videos_base):
    with database.get_db() as conn:
        job_id = insert_job(conn)
    with database.get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO processed_videos (
                job_id, job_name, name, file_path, file_size, resolution,
                framerate, quality, total_frames, duration_seconds, status,
                progress, created_at
            ) VALUES (?, 'Test Job', 'Gone', '1_Test Job/1_Gone/Gone.mp4', 42,
                      '640x480', 10, 'high', 0, 5, 'completed', 100,
                      '2026-01-01T00:00:00+00:00')
        """, (job_id,))
        conn.commit()
        video_id = cursor.lastrowid

    with pytest.raises(HTTPException) as exc:
        asyncio.run(edit_video(
            video_id,
            VideoEditRequest(name="Nope", start_seconds=0, end_seconds=3),
            BackgroundTasks(),
        ))
    assert exc.value.status_code == 400
    assert "not found" in exc.value.detail.lower()


def test_merge_endpoint_preserves_order_and_inherits_shared_job(isolated_db, videos_base, monkeypatch):
    with database.get_db() as conn:
        job_id = insert_job(conn)
    first_id, first_path = _seed_video(
        videos_base, job_id, name="First",
        relative=_rel("1_Test Job", "1_First", "First.mp4"),
        resolution="1280x720", framerate=24, duration_seconds=10.0,
    )
    second_id, second_path = _seed_video(
        videos_base, job_id, name="Second",
        relative=_rel("1_Test Job", "2_Second", "Second.mp4"),
        resolution="640x480", framerate=30, duration_seconds=5.5,
    )
    _patch_probe(monkeypatch, duration=10.0, width=1280, height=720, fps=24.0, frames=240)

    background = BackgroundTasks()
    result = asyncio.run(merge_videos(
        VideoMergeRequest(
            video_ids=[second_id, first_id, second_id],
            name="Joined",
            quality="high",
            encoder="libx264",
            delete_sources=True,
            tag_ids=[],
        ),
        background,
    ))

    VideoResponse.model_validate(result)
    assert result["name"] == "Joined"
    assert result["status"] == "processing"
    assert result["build_source"] == "merged"
    assert result["job_id"] == job_id
    assert result["resolution"] == "1280x720"
    assert result["framerate"] == 24
    expected_rel = _rel("1_Test Job", f"{result['id']}_Joined", "Joined.mp4")
    assert result["file_path"] == expected_rel

    task = background.tasks[0]
    assert task.func is video_editor.process_video_merge
    assert task.kwargs["source_video_ids"] == [second_id, first_id]
    assert task.kwargs["source_paths"] == [second_path, first_path]
    assert task.kwargs["width"] == 1280
    assert task.kwargs["height"] == 720
    assert task.kwargs["framerate"] == 24.0
    # Both clips have the same probed duration in this stub.
    assert task.kwargs["expected_duration"] == pytest.approx(20.0)
    assert task.kwargs["delete_sources"] is True


def test_merge_endpoint_unlinks_different_jobs_and_honors_overrides(isolated_db, videos_base, monkeypatch):
    with database.get_db() as conn:
        job_a = insert_job(conn, name="Job A", capture_path="1_Job A")
        job_b = insert_job(conn, name="Job B", capture_path="2_Job B")
    first_id, _ = _seed_video(
        videos_base, job_a, name="A",
        relative=_rel("1_Job A", "1_A", "A.mp4"),
    )
    second_id, _ = _seed_video(
        videos_base, job_b, name="B",
        relative=_rel("2_Job B", "2_B", "B.mp4"),
    )
    _patch_probe(monkeypatch, duration=6.0, width=640, height=480, fps=10.0)

    background = BackgroundTasks()
    result = asyncio.run(merge_videos(
        VideoMergeRequest(
            video_ids=[first_id, second_id],
            name="Mixed",
            resolution="320x240",
            framerate=20,
            quality="low",
            encoder="auto",
        ),
        background,
    ))

    assert result["job_id"] is None
    assert result["job_name"] is None
    expected_rel = _rel("edited", f"{result['id']}_Mixed", "Mixed.mp4")
    assert result["file_path"] == expected_rel
    assert result["resolution"] == "320x240"
    assert result["framerate"] == 20
    kwargs = background.tasks[0].kwargs
    assert kwargs["width"] == 320
    assert kwargs["height"] == 240
    assert kwargs["framerate"] == 20.0


def test_merge_endpoint_rejects_too_few_or_unfinished_sources(isolated_db, videos_base, monkeypatch):
    with database.get_db() as conn:
        job_id = insert_job(conn)
    first_id, _ = _seed_video(
        videos_base, job_id, name="One",
        relative=_rel("1_Test Job", "1_One", "One.mp4"),
    )
    _patch_probe(monkeypatch)

    with pytest.raises(HTTPException) as dup_exc:
        asyncio.run(merge_videos(
            VideoMergeRequest(video_ids=[first_id, first_id], name="Dup"),
            BackgroundTasks(),
        ))
    assert dup_exc.value.status_code == 400

    with pytest.raises(HTTPException) as missing_exc:
        asyncio.run(merge_videos(
            VideoMergeRequest(video_ids=[first_id, 999], name="Dup"),
            BackgroundTasks(),
        ))
    assert missing_exc.value.status_code == 404

    second_id, _ = _seed_video(
        videos_base, job_id, name="Processing",
        relative=_rel("1_Test Job", "2_Processing", "Processing.mp4"),
        status="processing",
    )
    with pytest.raises(HTTPException) as status_exc:
        asyncio.run(merge_videos(
            VideoMergeRequest(video_ids=[first_id, second_id], name="Nope"),
            BackgroundTasks(),
        ))
    assert status_exc.value.status_code == 400


# ---------------------------------------------------------------------------
# Background workers
# ---------------------------------------------------------------------------

def _fake_popen_writes_output(stderr_line, output_content=b"x" * 2048):
    original_popen = video_editor.subprocess.Popen

    def fake_popen(cmd, **kwargs):
        output_path = cmd[-1]
        script = (
            "import sys\n"
            f"open({output_path!r}, 'wb').write({output_content!r})\n"
            f"sys.stderr.write({stderr_line!r} + '\\n')\n"
            "sys.stderr.flush()\n"
        )
        return original_popen(
            [sys.executable, "-c", script],
            stdout=kwargs.get("stdout"),
            stderr=kwargs.get("stderr"),
            universal_newlines=kwargs.get("universal_newlines"),
        )

    return fake_popen


def test_process_video_edit_completes_and_deletes_source(
    monkeypatch, portable_selector, isolated_db, videos_base
):
    with database.get_db() as conn:
        job_id = insert_job(conn)
    source_id, source_path = _seed_video(videos_base, job_id, name="Original")

    background = BackgroundTasks()
    with monkeypatch.context() as patch:
        patch.setattr(
            videos_router, "probe_video",
            lambda path: {"duration": 12.0, "width": 640, "height": 480, "fps": 10.0, "frames": 120},
        )
        result = asyncio.run(edit_video(
            source_id,
            VideoEditRequest(
                name="Edited", start_seconds=1, end_seconds=5, speed=1,
                quality="high", delete_source=True,
            ),
            background,
        ))
    output_path = os.path.join(videos_base, result["file_path"])
    new_id = result["id"]

    monkeypatch.setattr(video_editor.encoders_module, "resolve", lambda encoder: "libx264")
    monkeypatch.setattr(
        video_editor.subprocess, "Popen",
        _fake_popen_writes_output("frame=1 time=00:00:02.00 bitrate=1kbits/s"),
    )
    monkeypatch.setattr(
        video_editor, "probe_video",
        lambda path: {"duration": 4.0, "width": 640, "height": 480, "fps": 10.0, "frames": 40},
    )
    monkeypatch.setattr(video_processor, "generate_thumbnail", lambda video_id, path: None)

    video_editor.process_video_edit(**background.tasks[0].kwargs)

    with database.get_db() as conn:
        row = conn.execute(
            "SELECT * FROM processed_videos WHERE id = ?", (new_id,)
        ).fetchone()
        source_row = conn.execute(
            "SELECT 1 FROM processed_videos WHERE id = ?", (source_id,)
        ).fetchone()
    assert row["status"] == "completed"
    assert row["progress"] == 100
    assert row["duration_seconds"] == pytest.approx(4.0)
    assert row["resolution"] == "640x480"
    assert row["file_size"] == 2048
    assert row["total_frames"] == 40
    assert row["completed_at"]
    assert source_row is None
    assert not os.path.exists(source_path)
    assert os.path.isfile(output_path)


def test_process_video_edit_failure_marks_video_failed_and_cleans_output(
    monkeypatch, portable_selector, isolated_db, videos_base
):
    with database.get_db() as conn:
        job_id = insert_job(conn)
    source_id, source_path = _seed_video(videos_base, job_id, name="Original")

    background = BackgroundTasks()
    with monkeypatch.context() as patch:
        patch.setattr(
            videos_router, "probe_video",
            lambda path: {"duration": 12.0, "width": 640, "height": 480, "fps": 10.0, "frames": 120},
        )
        result = asyncio.run(edit_video(
            source_id,
            VideoEditRequest(name="Broken", start_seconds=0, end_seconds=5),
            background,
        ))
    output_path = os.path.join(videos_base, result["file_path"])

    real_popen = subprocess.Popen

    def failing_popen(cmd, **kwargs):
        script = (
            "import sys\n"
            f"open({output_path!r}, 'wb').write(b'partial')\n"
            "sys.stderr.write('Conversion failed!\\n')\n"
            "sys.stderr.flush()\n"
            "sys.exit(1)\n"
        )
        return real_popen(
            [sys.executable, "-c", script],
            stdout=kwargs.get("stdout"),
            stderr=kwargs.get("stderr"),
            universal_newlines=kwargs.get("universal_newlines"),
        )

    monkeypatch.setattr(video_editor.encoders_module, "resolve", lambda encoder: "libx264")
    monkeypatch.setattr(video_editor.subprocess, "Popen", failing_popen)
    monkeypatch.setattr(video_processor, "generate_thumbnail", lambda video_id, path: None)

    video_editor.process_video_edit(**background.tasks[0].kwargs)

    with database.get_db() as conn:
        row = conn.execute(
            "SELECT status, error_message FROM processed_videos WHERE id = ?",
            (result["id"],),
        ).fetchone()
        source_row = conn.execute(
            "SELECT 1 FROM processed_videos WHERE id = ?", (source_id,)
        ).fetchone()
    assert row["status"] == "failed"
    assert "FFMPEG error" in row["error_message"]
    assert source_row is not None
    assert os.path.exists(source_path)
    assert not os.path.exists(output_path)


def test_process_video_merge_completes_and_deletes_sources(
    monkeypatch, portable_selector, isolated_db, videos_base
):
    with database.get_db() as conn:
        job_id = insert_job(conn)
    first_id, first_path = _seed_video(
        videos_base, job_id, name="First",
        relative=_rel("1_Test Job", "1_First", "First.mp4"),
    )
    second_id, second_path = _seed_video(
        videos_base, job_id, name="Second",
        relative=_rel("1_Test Job", "2_Second", "Second.mp4"),
    )

    background = BackgroundTasks()
    with monkeypatch.context() as patch:
        patch.setattr(
            videos_router, "probe_video",
            lambda path: {"duration": 5.0, "width": 640, "height": 480, "fps": 10.0, "frames": 50},
        )
        result = asyncio.run(merge_videos(
            VideoMergeRequest(
                video_ids=[first_id, second_id], name="Merged",
                delete_sources=True,
            ),
            background,
        ))
    new_id = result["id"]

    monkeypatch.setattr(video_editor.encoders_module, "resolve", lambda encoder: "libx264")
    monkeypatch.setattr(
        video_editor.subprocess, "Popen",
        _fake_popen_writes_output("frame=2 time=00:00:03.00 bitrate=1kbits/s"),
    )
    monkeypatch.setattr(
        video_editor, "probe_video",
        lambda path: {"duration": 10.0, "width": 640, "height": 480, "fps": 10.0, "frames": 100},
    )
    monkeypatch.setattr(video_processor, "generate_thumbnail", lambda video_id, path: None)

    video_editor.process_video_merge(**background.tasks[0].kwargs)

    with database.get_db() as conn:
        row = conn.execute(
            "SELECT * FROM processed_videos WHERE id = ?", (new_id,)
        ).fetchone()
        remaining = conn.execute("SELECT COUNT(*) FROM processed_videos").fetchone()[0]
    assert row["status"] == "completed"
    assert row["duration_seconds"] == pytest.approx(10.0)
    assert remaining == 1
    assert not os.path.exists(first_path)
    assert not os.path.exists(second_path)


def test_active_process_registry_supports_cancel_via_video_processor():
    class FakeProcess:
        def poll(self):
            return None

    process = FakeProcess()
    video_processor.register_active_process(9999, process)
    try:
        assert video_processor._active_processes[9999] is process
    finally:
        video_processor.unregister_active_process(9999)
    assert 9999 not in video_processor._active_processes
