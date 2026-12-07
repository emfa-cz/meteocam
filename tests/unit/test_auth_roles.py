"""Role enforcement in the shared verify_api_key dependency.

Viewer accounts are read-only: safe methods pass, state-changing methods are
rejected with 403. API keys and legacy (pre-users) sessions act as admin.
"""
import asyncio

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from backend import auth
from backend.database import get_db


def _request(method: str, token=None):
    headers = []
    if token:
        headers.append((b"cookie", f"meteocam_session={token}".encode()))
    scope = {
        "type": "http",
        "method": method,
        "headers": headers,
        "path": "/api/jobs/",
        "query_string": b"",
        "scheme": "http",
        "client": ("127.0.0.1", 1234),
        "server": ("test", 80),
    }
    return Request(scope)


def test_viewer_is_read_only(isolated_db):
    viewer = auth.create_user("viewer1", "password123", "viewer")
    token = auth.create_session(user_id=viewer["id"])

    result = asyncio.run(auth.verify_api_key(_request("GET", token)))
    assert result["username"] == "viewer1"
    assert result["role"] == "viewer"

    with pytest.raises(HTTPException) as exc:
        asyncio.run(auth.verify_api_key(_request("POST", token)))
    assert exc.value.status_code == 403


def test_admin_can_write(isolated_db):
    admin = auth.create_user("boss", "password123", "admin")
    token = auth.create_session(user_id=admin["id"])

    result = asyncio.run(auth.verify_api_key(_request("POST", token)))
    assert result["role"] == "admin"


def test_legacy_session_acts_as_admin(isolated_db):
    token = auth.create_session()

    result = asyncio.run(auth.verify_api_key(_request("POST", token)))
    assert result["role"] == "admin"


def test_api_key_acts_as_admin(isolated_db):
    with get_db() as conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES ('api_key', 'k-123', '') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )

    result = asyncio.run(auth.verify_api_key(_request("POST"), api_key_header="k-123"))
    assert result["role"] == "admin"


def test_require_admin_blocks_viewers_but_not_admins_or_keys(isolated_db):
    viewer = auth.create_user("viewer2", "password123", "viewer")
    viewer_token = auth.create_session(user_id=viewer["id"])
    with pytest.raises(HTTPException) as exc:
        auth.require_admin(_request("GET", viewer_token))
    assert exc.value.status_code == 403

    admin = auth.create_user("admin3", "password123", "admin")
    admin_token = auth.create_session(user_id=admin["id"])
    assert auth.require_admin(_request("GET", admin_token)) is True

    # No session at all (API-key path already validated by verify_api_key)
    assert auth.require_admin(_request("GET")) is True
