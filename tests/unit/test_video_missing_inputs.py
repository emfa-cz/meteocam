"""
Regression tests for silently truncated timelapse builds.

ffmpeg's concat demuxer logs "Impossible to open ..." and stops at the first
entry it cannot open, but still exits 0 — so a build with one missing snapshot
file used to be recorded as completed with only the frames before the gap.
These tests cover the two defences in process_video():

1. missing/empty files are dropped from the concat list (the rest of the day
   is still rendered), and
2. an output that is much shorter than the concat list asks for is marked
   failed instead of completed.
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, "/app")

from backend import config, database  # noqa: E402
from backend.services import video_processor  # noqa: E402

from conftest import insert_job  # noqa: E402


class _AlwaysReadySelector:
    """selectors.DefaultSelector stand-in that never blocks.

    The production watchdog uses select() on ffmpeg's stderr pipe, which is not
    supported for pipes on Windows. These tests replace ffmpeg with a process
    that writes one line and exits, so treating the pipe as always readable
    (readline() then blocks only until that line) keeps them portable without
    weakening the watchdog, which has its own Linux-only test.
    """

    def register(self, fileobj, events):
        self.fileobj = fileobj

    def select(self, timeout=None):
        return [(None, None)]

    def close(self):
        pass


@pytest.fixture
def portable_selector(monkeypatch):
    monkeypatch.setattr(
        video_processor.selectors, "DefaultSelector", _AlwaysReadySelector
    )


def _insert_processed_video_row(conn, job_id, name="truncation_test_video"):
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO processed_videos (
            job_id, job_name, name, file_path, file_size, resolution,
            framerate, quality, total_frames, duration_seconds, status,
            created_at
        ) VALUES (?, 'Test Job', ?, 'placeholder.mp4', 0, '1920x1080', 1,
                  'medium', 0, 0, 'processing', '2026-01-01T00:00:00+00:00')
    """, (job_id, name))
    conn.commit()
    return cursor.lastrowid


def _insert_capture(conn, job_id, relative_path, captured_at):
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO captures (job_id, file_path, file_size, captured_at) VALUES (?, ?, 10, ?)",
        (job_id, relative_path, captured_at),
    )
    conn.commit()
    return cursor.lastrowid


def _write_frame(captures_base, relative_path):
    absolute = os.path.join(captures_base, relative_path)
    os.makedirs(os.path.dirname(absolute), exist_ok=True)
    with open(absolute, "wb") as handle:
        handle.write(b"frame")
    return absolute


def _setup(isolated_db, captures_base, videos_base, frame_count, missing=()):
    """Create a job, N capture rows and their files (minus `missing` indices)."""
    with database.get_db() as conn:
        job_id = insert_job(conn)
        video_id = _insert_processed_video_row(conn, job_id)
        for index in range(frame_count):
            relative = f"1_Test Job/frame_{index:04d}.jpg"
            _insert_capture(
                conn, job_id, relative, f"2026-01-01T00:{index:02d}:00+00:00"
            )
            if index not in missing:
                _write_frame(captures_base, relative)
    return job_id, video_id


def _fake_popen_factory(output_path, stderr_line, captured_list):
    original_popen = video_processor.subprocess.Popen

    def fake_popen(cmd, **kwargs):
        # Keep the concat list for assertions before process_video deletes it.
        list_file = cmd[cmd.index('-i') + 1]
        with open(list_file, "r", encoding="utf-8") as handle:
            captured_list.append(handle.read())

        script = (
            "import sys\n"
            f"open({output_path!r}, 'wb').write(b'x')\n"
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


def test_missing_frame_is_skipped_and_rest_of_range_is_built(
    monkeypatch, portable_selector, isolated_db, captures_base, videos_base
):
    job_id, video_id = _setup(
        isolated_db, captures_base, videos_base, frame_count=3, missing=(1,)
    )
    output_path = str(Path(config.DEFAULT_VIDEOS_PATH) / "out.mp4")
    lists = []
    monkeypatch.setattr(
        video_processor.subprocess, "Popen",
        _fake_popen_factory(output_path, "frame=2 fps=1", lists),
    )
    # The fake output is not a real video; treat duration verification as
    # unavailable so this test focuses on the missing-input skip.
    monkeypatch.setattr(video_processor, "_probe_video_duration", lambda path: None)

    video_processor.process_video(
        video_id=video_id,
        job_dict={"id": job_id, "name": "Test Job"},
        resolution="1920x1080",
        framerate=1,
        quality="medium",
        start_capture_id=None,
        end_capture_id=None,
        start_time=None,
        end_time=None,
        output_path=output_path,
    )

    # Only the two readable frames are handed to ffmpeg.
    assert len(lists) == 1
    assert lists[0].count("file '") == 2
    assert "frame_0001.jpg" not in lists[0]

    with database.get_db() as conn:
        row = conn.execute(
            "SELECT status, total_frames FROM processed_videos WHERE id = ?",
            (video_id,),
        ).fetchone()
    assert row["status"] == "completed"
    assert row["total_frames"] == 2


def test_all_inputs_missing_fails_without_invoking_ffmpeg(
    monkeypatch, isolated_db, captures_base, videos_base
):
    job_id, video_id = _setup(
        isolated_db, captures_base, videos_base, frame_count=2, missing=(0, 1)
    )
    output_path = str(Path(config.DEFAULT_VIDEOS_PATH) / "out.mp4")

    def fail_popen(*args, **kwargs):
        raise AssertionError("ffmpeg must not run when every input is missing")

    monkeypatch.setattr(video_processor.subprocess, "Popen", fail_popen)

    video_processor.process_video(
        video_id=video_id,
        job_dict={"id": job_id, "name": "Test Job"},
        resolution="1920x1080",
        framerate=1,
        quality="medium",
        start_capture_id=None,
        end_capture_id=None,
        start_time=None,
        end_time=None,
        output_path=output_path,
    )

    with database.get_db() as conn:
        row = conn.execute(
            "SELECT status, error_message FROM processed_videos WHERE id = ?",
            (video_id,),
        ).fetchone()
    assert row["status"] == "failed"
    assert "No readable capture files" in row["error_message"]


def test_truncated_output_is_marked_failed_and_removed(
    monkeypatch, portable_selector, isolated_db, captures_base, videos_base
):
    """The reported bug: 3993 frames requested, ffmpeg exits 0 after 10s."""
    job_id, video_id = _setup(
        isolated_db, captures_base, videos_base, frame_count=3
    )
    output_path = str(Path(config.DEFAULT_VIDEOS_PATH) / "out.mp4")
    lists = []
    monkeypatch.setattr(
        video_processor.subprocess, "Popen",
        _fake_popen_factory(output_path, "frame=1 fps=1", lists),
    )
    # 3 frames at 1 fps should last 3s; 1s is far below the tolerance.
    monkeypatch.setattr(video_processor, "_probe_video_duration", lambda path: 1.0)

    video_processor.process_video(
        video_id=video_id,
        job_dict={"id": job_id, "name": "Test Job"},
        resolution="1920x1080",
        framerate=1,
        quality="medium",
        start_capture_id=None,
        end_capture_id=None,
        start_time=None,
        end_time=None,
        output_path=output_path,
    )

    with database.get_db() as conn:
        row = conn.execute(
            "SELECT status, error_message FROM processed_videos WHERE id = ?",
            (video_id,),
        ).fetchone()
    assert row["status"] == "failed"
    assert "truncated" in row["error_message"].lower()
    assert not os.path.exists(output_path), "the truncated output must not be left behind"


def test_truncation_detection_accepts_a_complete_output(monkeypatch):
    monkeypatch.setattr(video_processor, "_probe_video_duration", lambda path: 132.9)
    assert video_processor._detect_truncated_output("out.mp4", 3993, 30, 0) is None


def test_truncation_detection_falls_back_to_progress_frames(monkeypatch):
    """Without ffprobe, the parsed ffmpeg progress frame count is used."""
    monkeypatch.setattr(video_processor, "_probe_video_duration", lambda path: None)
    # 300 encoded frames of 3993 -> clearly truncated.
    message = video_processor._detect_truncated_output("out.mp4", 3993, 30, 300)
    assert message is not None
    assert "truncated" in message.lower()
    # A handful of frames behind the final progress report is tolerated.
    assert video_processor._detect_truncated_output("out.mp4", 3993, 30, 3990) is None
