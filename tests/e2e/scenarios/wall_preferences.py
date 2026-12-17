"""
Camera Wall preferences are stored globally per user account, not just in one
browser's localStorage.

The endpoints are session-based (they need a real user account to scope the
row) and allow viewer accounts to customize their own wall while keeping the
same admin role restrictions everywhere else. This scenario verifies auth,
validation, persistence across sessions, and per-user isolation.
"""
import os

from lib import ApiClient

ADMIN_PASSWORD = os.environ.get("METEOCAM_ADMIN_PASSWORD", "e2e-admin-password")
VIEWER_USER = "e2e-wall-viewer"
VIEWER_PASSWORD = "viewer-pass-123"


def run(ctx):
    base = ctx["base_url"]
    unauth = ctx["unauthenticated_client"]

    status, _ = unauth.get("/api/wall/preferences", expect=401)

    admin = ApiClient(base, keep_cookies=True)
    admin.post(
        "/api/auth/login",
        json_body={"username": "admin", "password": ADMIN_PASSWORD},
        expect=200,
    )

    # The admin row may already exist from a previous run against the same
    # volume; saving a known layout and reloading it is the important check.
    status, before = admin.get("/api/wall/preferences", expect=200)
    assert before.get("layout", {}).get("mode") in ("auto", "custom"), before

    payload = {
        "layout": {
            "mode": "custom",
            "aspect": 1920 / 810,
            "rects": {
                "1": {"x": 0.0, "y": 0.05, "w": 0.5, "h": 0.9},
                "2": {"x": 0.5, "y": 0.05, "w": 0.5, "h": 0.9},
            },
        },
        "options": {
            "showLabels": False,
            "snapGrid": False,
            "refreshSeconds": 15,
            "gap": 8,
        },
        "selection": [1, 2],
    }
    status, saved = admin.put("/api/wall/preferences", json_body=payload, expect=200)
    assert saved["updated_at"], f"save did not return a timestamp: {saved}"
    assert saved["layout"]["mode"] == "custom", saved
    assert saved["selection"] == [1, 2], saved

    # A different browser session for the same user sees the saved layout.
    second = ApiClient(base, keep_cookies=True)
    second.post(
        "/api/auth/login",
        json_body={"username": "admin", "password": ADMIN_PASSWORD},
        expect=200,
    )
    status, loaded = second.get("/api/wall/preferences", expect=200)
    assert loaded["updated_at"] == saved["updated_at"], loaded
    assert loaded["layout"]["aspect"] == payload["layout"]["aspect"], loaded
    assert set(loaded["layout"]["rects"]) == {"1", "2"}, loaded
    assert loaded["options"] == payload["options"], loaded
    assert loaded["selection"] == [1, 2], loaded

    # Invalid rectangles/options are rejected rather than stored.
    admin.put(
        "/api/wall/preferences",
        json_body={
            "layout": {
                "mode": "custom",
                "aspect": 1.5,
                "rects": {"1": {"x": 0.8, "y": 0.0, "w": 0.4, "h": 0.5}},
            }
        },
        expect=422,
    )

    # Viewer accounts are read-only for app data but can keep their own wall
    # preferences; they must not see or overwrite the admin's row.
    status, users = admin.get("/api/settings/users", expect=200)
    existing = [u for u in users if u["username"] == VIEWER_USER]
    if existing:
        admin.delete(f"/api/settings/users/{existing[0]['id']}", expect=204)
    status, viewer_user = admin.post(
        "/api/settings/users",
        json_body={
            "username": VIEWER_USER,
            "password": VIEWER_PASSWORD,
            "role": "viewer",
        },
        expect=201,
    )
    viewer = ApiClient(base, keep_cookies=True)
    viewer.post(
        "/api/auth/login",
        json_body={"username": VIEWER_USER, "password": VIEWER_PASSWORD},
        expect=200,
    )
    status, viewer_defaults = viewer.get("/api/wall/preferences", expect=200)
    assert viewer_defaults["updated_at"] is None, viewer_defaults
    viewer_payload = {
        "layout": {"mode": "auto", "aspect": None, "rects": {}},
        "options": {"showLabels": True, "snapGrid": True, "refreshSeconds": 10, "gap": 2},
        "selection": [],
    }
    status, viewer_saved = viewer.put(
        "/api/wall/preferences", json_body=viewer_payload, expect=200
    )
    assert viewer_saved["selection"] == [], viewer_saved

    status, admin_again = admin.get("/api/wall/preferences", expect=200)
    assert admin_again["layout"]["mode"] == "custom", admin_again
    assert admin_again["selection"] == [1, 2], admin_again

    # Clean up the temporary viewer account.
    admin.delete(f"/api/settings/users/{viewer_user['id']}", expect=204)

    # Reset the admin row so repeated runs against the same volume start clean.
    admin.put(
        "/api/wall/preferences",
        json_body={
            "layout": {"mode": "auto", "aspect": None, "rects": {}},
            "options": {"showLabels": True, "snapGrid": True, "refreshSeconds": 5, "gap": 4},
            "selection": None,
        },
        expect=200,
    )
