"""
Static-image source handling: capture only when the remote image changes.

Covers the three source modes ('auto', 'stream', 'image'), the conditional
HTTP checks (ETag/Last-Modified 304 and content-hash fallback), forced manual
captures, the DB migration, and the router resets that invalidate cached
change-detection state.
"""
import asyncio
import hashlib
import io

from PIL import Image

from backend.database import get_db, dict_from_row
from backend.services import image_capture


def _jpeg_bytes(color=(255, 0, 0), size=(32, 24)):
    """A tiny but valid JPEG, so thumbnail generation exercises real Pillow."""
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, format='JPEG')
    return buf.getvalue()


def _insert_job(conn, *, url='http://example.invalid/snapshot.jpg',
                source_mode='image', name='Static Cam'):
    now = '2026-01-01T00:00:00+00:00'
    conn.execute(
        """INSERT INTO jobs (
               name, url, stream_type, source_mode, start_datetime,
               interval_seconds, framerate, capture_path, naming_pattern,
               source_width, source_height, created_at, updated_at
           ) VALUES (?, ?, 'http', ?, ?, 60, 1, '1_Static', '{job_name}_{count}_{timestamp}',
                     32, 24, ?, ?)""",
        (name, url, source_mode, now, now, now),
    )
    conn.commit()
    return conn.execute("SELECT id FROM jobs ORDER BY id DESC LIMIT 1").fetchone()['id']


def _load_job(job_id):
    with get_db() as conn:
        return dict_from_row(conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())


def _capture_count(job_id):
    with get_db() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS c FROM captures WHERE job_id = ?", (job_id,)
        ).fetchone()['c']


def _fetch(body, etag='"v1"', last_modified='Wed, 01 Jan 2026 00:00:00 GMT', not_modified=False):
    """Build a fake ``_fetch_remote_image`` returning the given body/validators."""
    def _fn(url, _etag, _last_modified):
        return (not_modified, None if not_modified else body, etag, last_modified, 'image/jpeg')
    return _fn


class TestSchema:
    def test_new_columns_exist(self, isolated_db):
        with get_db() as conn:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
        assert {
            'source_mode', 'detected_source_mode',
            'image_etag', 'image_last_modified', 'image_hash',
        } <= cols

    def test_source_mode_defaults_to_auto(self, isolated_db):
        with get_db() as conn:
            job_id = _insert_job(conn, source_mode='auto')
        # A job inserted without an explicit source_mode still gets the default.
        with get_db() as conn:
            conn.execute(
                "INSERT INTO jobs (name, url, stream_type, start_datetime, interval_seconds,"
                " framerate, capture_path, naming_pattern, created_at, updated_at)"
                " VALUES ('x', 'http://e.invalid/a.jpg', 'http', '2026-01-01T00:00:00+00:00',"
                " 60, 1, '2_x', '{job_name}_{count}_{timestamp}',"
                " '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
            )
        with get_db() as conn:
            row = conn.execute("SELECT source_mode FROM jobs ORDER BY id DESC LIMIT 1").fetchone()
        assert row['source_mode'] == 'auto'


class TestStaticImageCapture:
    def test_first_capture_stores_and_remembers_hash(self, isolated_db, captures_base, monkeypatch):
        body = _jpeg_bytes()
        monkeypatch.setattr(image_capture, '_fetch_remote_image', _fetch(body))
        with get_db() as conn:
            job_id = _insert_job(conn)

        success, err, captured = image_capture.capture_image(_load_job(job_id))

        assert success and captured and err is None
        job = _load_job(job_id)
        assert job['image_hash'] == hashlib.sha256(body).hexdigest()
        assert job['image_etag'] == '"v1"'
        assert job['capture_count'] == 1
        assert _capture_count(job_id) == 1

    def test_unchanged_body_is_not_stored(self, isolated_db, captures_base, monkeypatch):
        body = _jpeg_bytes()
        monkeypatch.setattr(image_capture, '_fetch_remote_image', _fetch(body))
        with get_db() as conn:
            job_id = _insert_job(conn)
        image_capture.capture_image(_load_job(job_id))

        # Server ignores the conditional request and returns 200 with the same
        # bytes — the content hash must still suppress a duplicate.
        success, err, captured = image_capture.capture_image(_load_job(job_id))

        assert success and not captured and err is None
        assert _load_job(job_id)['capture_count'] == 1
        assert _capture_count(job_id) == 1

    def test_etag_304_is_not_stored(self, isolated_db, captures_base, monkeypatch):
        body = _jpeg_bytes()
        monkeypatch.setattr(image_capture, '_fetch_remote_image', _fetch(body))
        with get_db() as conn:
            job_id = _insert_job(conn)
        image_capture.capture_image(_load_job(job_id))

        monkeypatch.setattr(image_capture, '_fetch_remote_image',
                            _fetch(b'', not_modified=True))
        success, err, captured = image_capture.capture_image(_load_job(job_id))

        assert success and not captured and err is None
        assert _load_job(job_id)['capture_count'] == 1
        assert _capture_count(job_id) == 1

    def test_changed_body_is_stored(self, isolated_db, captures_base, monkeypatch):
        body = _jpeg_bytes(color=(255, 0, 0))
        monkeypatch.setattr(image_capture, '_fetch_remote_image', _fetch(body, etag='"v1"'))
        with get_db() as conn:
            job_id = _insert_job(conn)
        image_capture.capture_image(_load_job(job_id))

        new_body = _jpeg_bytes(color=(0, 0, 255))
        monkeypatch.setattr(image_capture, '_fetch_remote_image', _fetch(new_body, etag='"v2"'))
        success, err, captured = image_capture.capture_image(_load_job(job_id))

        assert success and captured and err is None
        job = _load_job(job_id)
        assert job['capture_count'] == 2
        assert job['image_hash'] == hashlib.sha256(new_body).hexdigest()
        assert _capture_count(job_id) == 2

    def test_force_stores_even_when_unchanged(self, isolated_db, captures_base, monkeypatch):
        body = _jpeg_bytes()
        monkeypatch.setattr(image_capture, '_fetch_remote_image', _fetch(body))
        with get_db() as conn:
            job_id = _insert_job(conn)
        image_capture.capture_image(_load_job(job_id))

        success, err, captured = image_capture.capture_image(_load_job(job_id), force=True)

        assert success and captured and err is None
        assert _load_job(job_id)['capture_count'] == 2
        assert _capture_count(job_id) == 2

    def test_restart_reuses_persisted_hash(self, isolated_db, captures_base, monkeypatch):
        """A fresh job dict (as after a restart) still skips an unchanged image."""
        body = _jpeg_bytes()
        monkeypatch.setattr(image_capture, '_fetch_remote_image', _fetch(body))
        with get_db() as conn:
            job_id = _insert_job(conn)
        image_capture.capture_image(_load_job(job_id))

        # Simulate the scheduler passing `force=False` after a restart.
        success, err, captured = image_capture.capture_image(_load_job(job_id))
        assert success and not captured


class TestSourceModeResolution:
    def test_explicit_image_and_stream_are_honored(self):
        base = {'id': 1, 'stream_type': 'http', 'url': 'http://x/y.jpg',
                'source_mode': 'image', 'detected_source_mode': None}
        assert image_capture._resolve_http_source_mode(dict(base)) == 'image'
        assert image_capture._resolve_http_source_mode({**base, 'source_mode': 'stream'}) == 'stream'

    def test_auto_detection_is_persisted_and_reused(self, isolated_db, monkeypatch):
        with get_db() as conn:
            job_id = _insert_job(conn, source_mode='auto')
        job = _load_job(job_id)

        calls = {'n': 0}

        def fake_detect(url, timeout=None):
            calls['n'] += 1
            return 'image'

        monkeypatch.setattr('backend.services.url_tester.detect_http_source_mode', fake_detect)

        assert image_capture._resolve_http_source_mode(job) == 'image'
        assert calls['n'] == 1
        assert _load_job(job_id)['detected_source_mode'] == 'image'

        # Second call reads the persisted value and never probes again.
        assert image_capture._resolve_http_source_mode(_load_job(job_id)) == 'image'
        assert calls['n'] == 1

    def test_auto_detection_failure_falls_back_to_stream(self, isolated_db, monkeypatch):
        with get_db() as conn:
            job_id = _insert_job(conn, source_mode='auto')
        monkeypatch.setattr('backend.services.url_tester.detect_http_source_mode',
                            lambda url, timeout=None: None)
        assert image_capture._resolve_http_source_mode(_load_job(job_id)) == 'stream'

    def test_stream_source_uses_http_capture_path(self, isolated_db, captures_base, monkeypatch):
        body = _jpeg_bytes()

        def fake_capture_http(url, output_path, quality, resolution):
            with open(output_path, 'wb') as f:
                f.write(body)
            return True, None

        monkeypatch.setattr(image_capture, '_capture_http', fake_capture_http)
        monkeypatch.setattr('backend.services.url_tester.detect_http_source_mode',
                            lambda url, timeout=None: 'stream')
        with get_db() as conn:
            job_id = _insert_job(conn, source_mode='auto')

        # Stream jobs never consult the static-image change detection.
        monkeypatch.setattr(image_capture, '_fetch_remote_image',
                            lambda *a: (_ for _ in ()).throw(AssertionError('should not fetch image')))
        success, err, captured = image_capture.capture_image(_load_job(job_id))
        assert success and captured and err is None


class TestDetectionHelpers:
    def test_looks_like_image(self):
        from backend.services.url_tester import _looks_like_image
        assert _looks_like_image(_jpeg_bytes())
        assert not _looks_like_image(b'\x00\x01\x02not-an-image')
        assert _looks_like_image(b'RIFF\x00\x00\x00\x00WEBPVP8 ')

    def test_classify_content_types(self):
        from backend.services.url_tester import _classify_http_source
        assert _classify_http_source({'Content-Type': 'image/jpeg'}) == 'image'
        assert _classify_http_source({'Content-Type': 'image/png'}) == 'image'
        assert _classify_http_source(
            {'Content-Type': 'multipart/x-mixed-replace; boundary=frame'}) == 'stream'
        assert _classify_http_source({'Content-Type': 'video/mp4'}) == 'stream'
        assert _classify_http_source({'Content-Type': 'text/html'}) is None
        assert _classify_http_source(None) is None


class TestRouterResets:
    def test_url_change_clears_cached_image_state(self, isolated_db, captures_base):
        from backend.models import JobUpdate
        from backend.routers.jobs import update_job

        with get_db() as conn:
            job_id = _insert_job(conn)
            conn.execute(
                "UPDATE jobs SET image_hash='abc', image_etag='\"x\"',"
                " image_last_modified='y', detected_source_mode='image' WHERE id = ?",
                (job_id,),
            )
            conn.commit()

        asyncio.run(update_job(job_id, JobUpdate(
            url='http://example.invalid/other.jpg', stream_type='http')))

        job = _load_job(job_id)
        assert job['image_hash'] is None
        assert job['image_etag'] is None
        assert job['image_last_modified'] is None
        assert job['detected_source_mode'] is None

    def test_source_mode_change_clears_cached_image_state(self, isolated_db, captures_base):
        from backend.models import JobUpdate
        from backend.routers.jobs import update_job

        with get_db() as conn:
            job_id = _insert_job(conn)
            conn.execute(
                "UPDATE jobs SET image_hash='abc', detected_source_mode='stream' WHERE id = ?",
                (job_id,),
            )
            conn.commit()

        asyncio.run(update_job(job_id, JobUpdate(source_mode='image')))

        job = _load_job(job_id)
        assert job['source_mode'] == 'image'
        assert job['image_hash'] is None
        assert job['detected_source_mode'] is None
