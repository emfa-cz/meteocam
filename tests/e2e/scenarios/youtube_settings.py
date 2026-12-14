"""YouTube upload configuration (settings + per-job fields).

This scenario deliberately never makes a real upload: a real YouTube upload
needs live OAuth credentials and a network call to Google, which the E2E suite
must not depend on. Instead it verifies the deterministic, offline parts:

* the global OAuth credentials round-trip through the settings API,
* per-job YouTube fields persist through the jobs API,
* queueing a manual upload without configured credentials is rejected, and
* the upload state columns are exposed on the video resource.

Template rendering / metadata building are covered by the backend unit tests.
"""


def run(ctx):
    client = ctx["client"]
    job_id = ctx["job_id"]
    video_id = ctx["video_id"]

    # Fresh install: nothing configured yet.
    status, body = client.get("/api/settings/youtube", expect=200)
    assert body.get("configured") is False, f"expected unconfigured YouTube settings: {body}"

    # Store credentials and read them back.
    credentials = {
        "client_id": "e2e.apps.googleusercontent.com",
        "client_secret": "e2e-secret",
        "refresh_token": "e2e-refresh",
    }
    status, body = client.put("/api/settings/youtube", json_body=credentials, expect=200)
    assert body.get("configured") is True, f"credentials not reported configured: {body}"

    status, body = client.get("/api/settings/youtube", expect=200)
    assert body.get("client_id") == credentials["client_id"], f"client id not persisted: {body}"
    assert body.get("refresh_token") == credentials["refresh_token"], "refresh token not persisted"

    # Per-job YouTube fields persist.
    status, job = client.patch(f"/api/jobs/{job_id}", json_body={
        "youtube_upload_enabled": True,
        "youtube_title_template": "{job_name} - {capture_date}",
        "youtube_description_template": "{frames} frames",
        "youtube_privacy_status": "public",
        "youtube_category_id": "28",
        "youtube_tags": "timelapse, weather",
        "youtube_playlist_id": "PL-e2e-test",
        "youtube_upload_thumbnail": False,
    }, expect=200)
    assert job["youtube_upload_enabled"] == 1, f"upload toggle not persisted: {job}"
    assert job["youtube_title_template"] == "{job_name} - {capture_date}"
    assert job["youtube_privacy_status"] == "public"
    assert job["youtube_category_id"] == "28"
    assert job["youtube_playlist_id"] == "PL-e2e-test"
    assert job["youtube_upload_thumbnail"] == 0

    # The video resource exposes the (empty) upload state.
    status, video = client.get(f"/api/videos/{video_id}", expect=200)
    assert video.get("youtube_upload_status") in (None, ""), f"unexpected upload status: {video}"

    # Clearing the credentials makes a manual upload fail fast, without network.
    client.put("/api/settings/youtube", json_body={
        "client_id": "", "client_secret": "", "refresh_token": "",
    }, expect=200)
    status, body = client.get("/api/settings/youtube", expect=200)
    assert body.get("configured") is False, "credentials not cleared"

    status, body = client.post(f"/api/videos/{video_id}/youtube/upload", expect=400)
    assert "not configured" in (body.get("detail") or ""), f"unexpected rejection: {body}"
