"""
The API is closed to unauthenticated callers, and the web UI authenticates with
a real server-side session cookie — not a client-side screen that only hides
data it already fetched.

The API-key path is exercised by every other scenario (the shared client sends
`X-API-Key`); here we cover the browser login flow: wrong password, login,
cookie-based access without any API key, password change and logout.
"""
import os

from lib import ApiClient

ADMIN_PASSWORD = os.environ.get("METEOCAM_ADMIN_PASSWORD", "e2e-admin-password")
NEXT_PASSWORD = ADMIN_PASSWORD + "-rotated"


def run(ctx):
    unauth = ctx["unauthenticated_client"]

    status, body = unauth.get("/api/jobs/")
    assert status == 401, f"expected 401 without credentials, got {status}: {body}"

    status, body = unauth.get("/api/auth/status", expect=200)
    assert body["authenticated"] is False, f"expected signed out, got: {body}"
    assert body["password_set"] is True, f"expected a configured password, got: {body}"

    # Forging same-origin headers must not be a substitute for a credential.
    status, body = unauth.get(
        "/api/jobs/", headers={"Referer": ctx["base_url"] + "/jobs"}
    )
    assert status == 401, f"forged Referer must not bypass auth, got {status}: {body}"

    status, body = unauth.post(
        "/api/auth/login", json_body={"password": "definitely-wrong"}, expect=401
    )

    session = ApiClient(ctx["base_url"], keep_cookies=True)
    status, body = session.post(
        "/api/auth/login", json_body={"password": ADMIN_PASSWORD}, expect=200
    )
    assert body["authenticated"] is True, f"login failed: {body}"

    status, body = session.get("/api/jobs/", expect=200)
    assert isinstance(body, list), f"expected job list via session, got: {body}"

    # Password change flow: validation, wrong current password, success.
    status, body = session.post(
        "/api/auth/password",
        json_body={"current_password": ADMIN_PASSWORD, "new_password": "short"},
        expect=400,
    )
    # A wrong current password is a 400 (not 401): the session itself is valid
    # and only the supplied value is wrong, so the SPA must not treat it as an
    # expired session and bounce to the login screen.
    status, body = session.post(
        "/api/auth/password",
        json_body={"current_password": "wrong", "new_password": NEXT_PASSWORD},
        expect=400,
    )
    status, body = session.post(
        "/api/auth/password",
        json_body={"current_password": ADMIN_PASSWORD, "new_password": NEXT_PASSWORD},
        expect=200,
    )

    # The rotated password works and the browser keeps a valid session.
    session.get("/api/jobs/", expect=200)
    rotated = ApiClient(ctx["base_url"], keep_cookies=True)
    rotated.post("/api/auth/login", json_body={"password": NEXT_PASSWORD}, expect=200)

    # Restore the password the container is configured with so a second run
    # against the same volume behaves identically.
    status, body = session.post(
        "/api/auth/password",
        json_body={"current_password": NEXT_PASSWORD, "new_password": ADMIN_PASSWORD},
        expect=200,
    )

    status, body = session.post("/api/auth/logout", expect=200)
    assert body["authenticated"] is False, f"logout failed: {body}"

    status, body = session.get("/api/jobs/")
    assert status == 401, f"session must be dead after logout, got {status}: {body}"
