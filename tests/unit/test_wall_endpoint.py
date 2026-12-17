"""
Unit coverage for the camera wall listing endpoint (/api/jobs/wall).

The wall needs every job — not just pinned dashboard jobs — plus the identity
of each job's newest snapshot so the browser can swap in fresh frames. The
HTTP side (auth, live updates, SPA route) is covered by the dashboard E2E
scenario; these tests pin down the query's ordering and latest-capture choice.
"""
import asyncio

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from starlette.requests import Request

from backend import auth
from backend.database import get_db
from backend.helpers.slug_helpers import RESERVED_SLUGS
from backend.models import WallPreferencesPayload
from backend.routers.jobs import list_wall_jobs
from backend.routers.wall import get_wall_preferences, update_wall_preferences


def _insert_job(conn, job_id, name, slug):
    conn.execute(
        """
        INSERT INTO jobs (
            id, name, url, stream_type, start_datetime, interval_seconds,
            framerate, capture_path, naming_pattern, slug, created_at, updated_at
        ) VALUES (?, ?, 'http://example.invalid/stream.jpg', 'http',
                  '2026-01-01T00:00:00+00:00', 60, 1, '', '{count}', ?,
                  '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')
        """,
        (job_id, name, slug),
    )


def _insert_capture(conn, job_id, file_path, captured_at):
    cursor = conn.execute(
        """
        INSERT INTO captures (job_id, file_path, file_size, captured_at)
        VALUES (?, ?, 100, ?)
        """,
        (job_id, file_path, captured_at),
    )
    return cursor.lastrowid


def test_wall_lists_every_job_sorted_by_name_with_latest_capture(isolated_db):
    with get_db() as conn:
        _insert_job(conn, 1, "Zeta Camera", "zeta-camera")
        _insert_job(conn, 2, "alpha camera", "alpha-camera")
        _insert_job(conn, 3, "Middle Camera", "middle-camera")

        old_z = _insert_capture(conn, 1, "z/old.jpg", "2026-01-01T10:00:00+00:00")
        new_z = _insert_capture(conn, 1, "z/new.jpg", "2026-01-01T11:00:00+00:00")
        old_a = _insert_capture(conn, 2, "a/old.jpg", "2026-01-01T09:00:00+00:00")
        new_a = _insert_capture(conn, 2, "a/new.jpg", "2026-01-01T12:00:00+00:00")
        # Same timestamp as the previous capture: the higher id still wins.
        tie_a = _insert_capture(conn, 2, "a/tie.jpg", "2026-01-01T12:00:00+00:00")

    jobs = asyncio.run(list_wall_jobs())

    assert [job.name for job in jobs] == ["alpha camera", "Middle Camera", "Zeta Camera"]

    by_name = {job.name: job for job in jobs}
    assert by_name["alpha camera"].capture_id == tie_a
    assert by_name["alpha camera"].captured_at == "2026-01-01T12:00:00+00:00"
    assert by_name["alpha camera"].slug == "alpha-camera"
    assert by_name["Zeta Camera"].capture_id == new_z
    assert by_name["Middle Camera"].capture_id is None
    assert by_name["Middle Camera"].captured_at is None

    # Sanity: the older captures exist but are never reported as the latest.
    assert old_z != new_z and old_a != new_a and tie_a != new_a


def test_wall_is_a_reserved_spa_route():
    assert "wall" in RESERVED_SLUGS


def _session_request(method, token):
    headers = []
    if token:
        headers.append((b"cookie", f"meteocam_session={token}".encode()))
    scope = {
        "type": "http",
        "method": method,
        "headers": headers,
        "path": "/api/wall/preferences",
        "query_string": b"",
        "scheme": "http",
        "client": ("127.0.0.1", 1234),
        "server": ("test", 80),
    }
    return Request(scope)


def _session_owner(method, token):
    request = _session_request(method, token)
    return request, auth.require_session_user(request)


def _preferences_payload(**overrides):
    payload = {
        "layout": {
            "mode": "custom",
            "aspect": 1920 / 810,
            "rects": {
                "1": {"x": 0.0, "y": 0.0, "w": 0.5, "h": 0.8},
                "2": {"x": 0.5, "y": 0.2, "w": 0.5, "h": 0.8},
            },
        },
        "options": {
            "showLabels": False,
            "snapGrid": False,
            "refreshSeconds": 15,
            "gap": 8,
        },
        "selection": [2, 1, 2],
    }
    payload.update(overrides)
    return WallPreferencesPayload.model_validate(payload)


def test_wall_preferences_are_stored_per_user_and_shared_across_sessions(isolated_db):
    admin = auth.create_user("walladmin", "password123", "admin")
    token_a = auth.create_session(user_id=admin["id"])
    token_b = auth.create_session(user_id=admin["id"])
    request, user = _session_owner("GET", token_a)

    default = asyncio.run(get_wall_preferences(request, user))
    assert default.updated_at is None
    assert default.layout.mode == "auto"
    assert default.layout.rects == {}
    assert default.options.showLabels is True
    assert default.options.refreshSeconds == 5
    assert default.selection is None

    saved = asyncio.run(
        update_wall_preferences(_preferences_payload(), request, user)
    )
    assert saved.updated_at
    assert saved.selection == [2, 1]

    # A second browser/session signed in to the same account sees the layout.
    request_b, user_b = _session_owner("GET", token_b)
    loaded = asyncio.run(get_wall_preferences(request_b, user_b))
    assert loaded.updated_at == saved.updated_at
    assert loaded.layout.mode == "custom"
    assert loaded.layout.aspect == pytest.approx(1920 / 810)
    assert set(loaded.layout.rects) == {1, 2}
    assert loaded.layout.rects[1].w == pytest.approx(0.5)
    assert loaded.options.model_dump() == {
        "showLabels": False,
        "snapGrid": False,
        "refreshSeconds": 15,
        "gap": 8,
    }
    assert loaded.selection == [2, 1]

    # Another account starts with defaults and cannot overwrite the first.
    viewer = auth.create_user("wallviewer", "password123", "viewer")
    viewer_request, viewer_user = _session_owner("PUT", auth.create_session(user_id=viewer["id"]))
    viewer_saved = asyncio.run(
        update_wall_preferences(
            _preferences_payload(
                layout={"mode": "auto", "aspect": None, "rects": {}},
                selection=[],
            ),
            viewer_request,
            viewer_user,
        )
    )
    assert viewer_saved.layout.mode == "auto"
    assert viewer_saved.selection == []

    request_a, user_a = _session_owner("GET", token_a)
    still_admin = asyncio.run(get_wall_preferences(request_a, user_a))
    assert still_admin.layout.mode == "custom"
    assert still_admin.selection == [2, 1]

    # Deleting an account removes its personal preferences too.
    auth.delete_user(viewer["id"])
    with get_db() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM user_wall_preferences WHERE owner = ?",
            (f"user:{viewer['id']}",),
        ).fetchone()
    assert row["cnt"] == 0


def test_wall_preferences_auto_layout_drops_stale_rects(isolated_db):
    admin = auth.create_user("wallreset", "password123", "admin")
    token = auth.create_session(user_id=admin["id"])
    request, user = _session_owner("PUT", token)
    payload = _preferences_payload(
        layout={
            "mode": "auto",
            "aspect": 2,
            "rects": {"1": {"x": 0, "y": 0, "w": 0.5, "h": 0.5}},
        }
    )
    saved = asyncio.run(update_wall_preferences(payload, request, user))
    assert saved.layout.mode == "auto"
    assert saved.layout.aspect is None
    assert saved.layout.rects == {}


def test_wall_preferences_validate_layout_options_and_selection():
    with pytest.raises(ValidationError):
        _preferences_payload(
            layout={
                "mode": "custom",
                "aspect": 1.5,
                "rects": {"1": {"x": 0.8, "y": 0.0, "w": 0.4, "h": 0.5}},
            }
        )
    with pytest.raises(ValidationError):
        _preferences_payload(
            layout={"mode": "custom", "aspect": None, "rects": {}}
        )
    with pytest.raises(ValidationError):
        _preferences_payload(
            options={"showLabels": True, "snapGrid": True, "refreshSeconds": 7, "gap": 4}
        )
    with pytest.raises(ValidationError):
        _preferences_payload(
            options={"showLabels": True, "snapGrid": True, "refreshSeconds": 5, "gap": 99}
        )
    with pytest.raises(ValidationError):
        _preferences_payload(selection=[1, -2])


def test_wall_preferences_require_a_signed_in_session(isolated_db):
    with pytest.raises(HTTPException) as exc:
        auth.require_session_user(_session_request("GET", None))
    assert exc.value.status_code == 401
