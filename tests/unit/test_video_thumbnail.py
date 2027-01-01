"""Tests for WebP video thumbnails and interesting-moment selection."""
import io
import os

from PIL import Image, ImageDraw

from backend.database import get_db
from backend.services import video_thumbnail
from conftest import insert_job


def _bright_pattern(size=(96, 54)):
    img = Image.new("RGB", size, (24, 24, 24))
    draw = ImageDraw.Draw(img)
    w, h = size
    draw.rectangle([0, 0, w // 3, h], fill=(255, 40, 40))
    draw.rectangle([w // 3, 0, 2 * w // 3, h], fill=(40, 255, 40))
    draw.rectangle([2 * w // 3, 0, w, h], fill=(40, 40, 255))
    draw.rectangle([w // 4, h // 4, 3 * w // 4, 3 * h // 4], fill=(255, 240, 200))
    return img


def _dark_frame(size=(96, 54)):
    return Image.new("RGB", size, (8, 8, 12))


def test_choose_interesting_index_prefers_bright_colourful_moment():
    frames = [_dark_frame() for _ in range(4)]
    frames.append(_bright_pattern())
    frames.append(_dark_frame())
    assert video_thumbnail.choose_interesting_index(frames) == 4


def test_thumbnail_path_and_media_type():
    path = video_thumbnail.get_video_thumbnail_path("/timelapses/Job/video.mp4")
    assert path.endswith("video_thumb.webp")
    assert video_thumbnail.thumbnail_media_type(path) == "image/webp"
    assert video_thumbnail.thumbnail_media_type("video_thumb.jpg") == "image/jpeg"


def test_save_webp_encodes_and_resizes(tmp_path):
    buf = io.BytesIO()
    _bright_pattern((400, 200)).save(buf, format="PNG")
    target = str(tmp_path / "thumb.webp")
    assert video_thumbnail._save_webp(buf.getvalue(), target, 100, 80)
    assert os.path.isfile(target)
    with open(target, "rb") as handle:
        assert handle.read(4) == b"RIFF"
    with Image.open(target) as img:
        assert img.format == "WEBP"
        assert img.width == 100


def test_falls_back_to_middle_when_sampling_fails(tmp_path, monkeypatch):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"not a real video")
    target = str(tmp_path / "video_thumb.webp")
    seen = []

    monkeypatch.setattr(video_thumbnail, "_probe_duration", lambda p: 10.0)
    monkeypatch.setattr(video_thumbnail, "_sample_frames", lambda p, d, c: [])

    buf = io.BytesIO()
    _bright_pattern((96, 54)).save(buf, format="PNG")
    png = buf.getvalue()

    def fake_extract(path, timestamp):
        seen.append(timestamp)
        return png

    monkeypatch.setattr(video_thumbnail, "_extract_frame_png", fake_extract)
    assert video_thumbnail.generate_thumbnail_file(
        str(video), target, max_width=96, quality=75, sample_count=4,
    )
    assert seen[0] == 5.0
    assert os.path.isfile(target)


def test_generate_video_thumbnail_updates_db_as_webp_and_removes_legacy_jpg(
    isolated_db, videos_base, monkeypatch,
):
    video_rel = os.path.join("1_Test Job", "1_Video", "Video.mp4")
    video_abs = os.path.join(videos_base, video_rel)
    os.makedirs(os.path.dirname(video_abs), exist_ok=True)
    with open(video_abs, "wb") as handle:
        handle.write(b"video")
    legacy_rel = os.path.join("1_Test Job", "1_Video", "Video_thumb.jpg")
    legacy_abs = os.path.join(videos_base, legacy_rel)
    with open(legacy_abs, "wb") as handle:
        handle.write(b"old thumb")

    with get_db() as conn:
        job_id = insert_job(conn)
        conn.execute(
            """
            INSERT INTO processed_videos (
                job_id, job_name, name, file_path, file_size, resolution,
                framerate, quality, total_frames, duration_seconds, status,
                created_at, thumbnail_path
            ) VALUES (?, 'Test Job', 'Video', ?, 5, '1920x1080', 30, 'high',
                      10, 1, 'completed', '2026-01-01T00:00:00+00:00', ?)
            """,
            (job_id, video_rel, legacy_rel),
        )
        video_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.commit()

    def fake_generate(video_path, thumb_path):
        with open(thumb_path, "wb") as handle:
            handle.write(b"RIFF\x00\x00\x00\x00WEBP")
        return True

    monkeypatch.setattr(video_thumbnail, "generate_thumbnail_file", fake_generate)

    result = video_thumbnail.generate_video_thumbnail(
        video_id, video_abs, timelapses_path=videos_base,
    )
    expected_rel = os.path.join("1_Test Job", "1_Video", "Video_thumb.webp")
    assert result and result.endswith("Video_thumb.webp")
    assert os.path.isfile(result)
    assert not os.path.exists(legacy_abs)

    with get_db() as conn:
        row = conn.execute(
            "SELECT thumbnail_path FROM processed_videos WHERE id = ?",
            (video_id,),
        ).fetchone()
    assert row["thumbnail_path"] == expected_rel
