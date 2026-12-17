"""
Cover the dashboard "Live Cameras" feature:

  * slug assignment — uniqueness, reserved-path avoidance, rename
  * pinning/unpinning jobs and the max-3 cap (including slot reuse)
  * GET /api/jobs/dashboard — ordering and latest-capture payload
  * GET /api/jobs/wall — every job plus its newest snapshot, and the /wall SPA route
  * GET /<slug> — serves the newest snapshot as a plain JPEG, requires auth,
    and keeps the SPA routes working

"Newest" is asserted against the captures table read straight from the DB and
the file on disk, not against image bytes: the suite's capture source is a
seeded picsum URL that returns identical bytes every time, so bytes can't
distinguish an old frame from a new one.
"""
import os
import sqlite3
from datetime import datetime, timedelta, timezone

PICSUM_URL = "https://picsum.photos/seed/meteocam-e2e/200.jpg"
DB_PATH = os.environ.get("METEOCAM_DB_PATH", "/app/data/meteocam.db")
CAPTURES_DIR = "/captures"


def _make_job(client, name):
    """Create a job (unpinned) and return the created body."""
    payload = {
        "name": name,
        "url": PICSUM_URL,
        "stream_type": "http",
        "start_datetime": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "interval_seconds": 10,
        "framerate": 30,
    }
    status, body = client.post("/api/jobs/", json_body=payload, expect=201)
    assert body.get("slug"), f"job created without a slug: {body}"
    return body


def _pinned_ids(client):
    status, dashboard = client.get("/api/jobs/dashboard", expect=200)
    return [d["id"] for d in dashboard]


def _newest_capture_on_disk(job_id):
    """(capture_id, absolute path) of a job's newest capture, read from the DB."""
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT id, file_path FROM captures WHERE job_id = ? "
            "ORDER BY captured_at DESC, id DESC LIMIT 1",
            (job_id,),
        ).fetchone()
    finally:
        conn.close()
    assert row, f"job {job_id} has no captures on disk"
    return row[0], os.path.join(CAPTURES_DIR, row[1])


def _pin(client, job_id, expect=200):
    return client.patch(f"/api/jobs/{job_id}", json_body={"dashboard_enabled": True}, expect=expect)


def _unpin(client, job_id, expect=200):
    return client.patch(f"/api/jobs/{job_id}", json_body={"dashboard_enabled": False}, expect=expect)


def run(ctx):
    client = ctx["client"]
    unauth = ctx["unauthenticated_client"]
    main_job_id = ctx["job_id"]

    # ------------------------------------------------------------------ slugs
    status, main_job = client.get(f"/api/jobs/{main_job_id}", expect=200)
    assert main_job["slug"] == "e2e-test-job", f"unexpected slug for the shared job: {main_job}"

    # A job named after one of the app's own SPA routes must not be given that
    # slug, or it would shadow the route.
    reserved = _make_job(client, "Storage")
    assert reserved["slug"] != "storage", f"job slugged as a reserved SPA path: {reserved}"

    # Names that slugify identically must not collide.
    dup_a = _make_job(client, "Front Yard")
    dup_b = _make_job(client, "front  yard!")
    assert dup_a["slug"] != dup_b["slug"], f"colliding slugs: {dup_a['slug']} / {dup_b['slug']}"

    # A name with no usable ASCII falls back to a job-id-based slug.
    unicode_job = _make_job(client, "カメラ")
    assert unicode_job["slug"].startswith("job-"), f"expected a job-id fallback: {unicode_job}"

    # ---------------------------------------------------------------- pinning
    status, first = _pin(client, main_job_id)
    assert first["dashboard_enabled"] == 1, f"job was not pinned: {first}"
    assert first["dashboard_order"] == 0, f"the first pin should be order 0: {first}"

    # Re-pinning an already-pinned job is idempotent — it must not consume a slot.
    status, again = _pin(client, main_job_id)
    assert again["dashboard_order"] == 0, f"re-pinning changed the order: {again}"

    status, second = _pin(client, dup_a["id"])
    status, third = _pin(client, dup_b["id"])
    assert third["dashboard_order"] == 2, f"the third pin should be order 2: {third}"
    assert _pinned_ids(client) == [main_job_id, dup_a["id"], dup_b["id"]], "dashboard order is wrong"

    # A fourth pin is rejected and must not consume a slot.
    status, body = _pin(client, unicode_job["id"], expect=409)
    assert "3 jobs" in str(body.get("detail", "")), f"unhelpful 409 detail: {body}"
    assert _pinned_ids(client) == [main_job_id, dup_a["id"], dup_b["id"]], "rejected pin leaked in"

    # Unpinning compacts the remaining order, and the freed slot is reusable.
    status, freed = _unpin(client, dup_b["id"])
    assert freed["dashboard_order"] == 0, f"an unpinned job should have order 0: {freed}"
    assert _pinned_ids(client) == [main_job_id, dup_a["id"]], f"after unpin: {_pinned_ids(client)}"

    status, reused = _pin(client, dup_b["id"])
    assert reused["dashboard_order"] == 2, f"the freed slot should be order 2: {reused}"

    # A pinned job with no captures yet is still listed, with null capture fields.
    _unpin(client, dup_a["id"])
    status, _ = _pin(client, reserved["id"])
    assert _pinned_ids(client) == [main_job_id, dup_b["id"], reserved["id"]], (
        f"unexpected dashboard contents: {_pinned_ids(client)}"
    )
    status, dashboard = client.get("/api/jobs/dashboard", expect=200)
    empty = [d for d in dashboard if d["id"] == reserved["id"]][0]
    assert empty["capture_id"] is None and empty["captured_at"] is None, (
        f"a job with no captures reported one: {empty}"
    )
    _unpin(client, reserved["id"])

    # ------------------------------------------------------- static slug URL
    slug = main_job["slug"]

    status, body = unauth.request("GET", f"/{slug}", raw=True)
    assert status == 401, f"GET /{slug} must require auth by default, got {status}"

    # Opting the job into a public URL removes the requirement, so the URL is
    # usable as a bare <img> embed from a page that isn't the Meteocam host.
    status, opened = client.patch(
        f"/api/jobs/{main_job_id}", json_body={"snapshot_public": True}, expect=200
    )
    assert opened["snapshot_public"] == 1, f"snapshot_public was not persisted: {opened}"

    status, body = unauth.request("GET", f"/{slug}", raw=True)
    assert status == 200, f"a public snapshot URL should not require auth, got {status}"
    assert body[:2] == b"\xff\xd8", f"public GET /{slug} did not return a JPEG: {body[:16]!r}"

    # Turning it back off restores the protection.
    client.patch(f"/api/jobs/{main_job_id}", json_body={"snapshot_public": False}, expect=200)
    status, body = unauth.request("GET", f"/{slug}", raw=True)
    assert status == 401, f"revoking public access should restore auth, got {status}"

    status, served = client.request("GET", f"/{slug}", raw=True)
    assert status == 200, f"GET /{slug} -> {status}"
    assert served[:2] == b"\xff\xd8", f"GET /{slug} did not return a JPEG: {served[:16]!r}"

    # It serves the newest capture's file, byte for byte.
    capture_id, disk_path = _newest_capture_on_disk(main_job_id)
    with open(disk_path, "rb") as f:
        on_disk = f.read()
    assert served == on_disk, (
        f"GET /{slug} did not serve the newest capture ({disk_path})"
    )

    # After a new capture the same URL serves the new frame, with no path change.
    status, _ = client.post(f"/api/jobs/{main_job_id}/capture", expect=200)
    new_capture_id, new_disk_path = _newest_capture_on_disk(main_job_id)
    assert new_capture_id != capture_id, f"manual capture produced no newer snapshot ({capture_id})"

    status, refreshed = client.request("GET", f"/{slug}", raw=True)
    with open(new_disk_path, "rb") as f:
        new_on_disk = f.read()
    assert refreshed == new_on_disk, (
        f"GET /{slug} did not pick up the new snapshot ({new_disk_path})"
    )

    # The dashboard listing reports that same new capture.
    status, dashboard = client.get("/api/jobs/dashboard", expect=200)
    entry = [d for d in dashboard if d["id"] == main_job_id][0]
    assert entry["capture_id"] == new_capture_id, (
        f"dashboard reports capture {entry['capture_id']}, newest is {new_capture_id}"
    )
    status, listed = client.get(
        f"/api/captures/?job_id={main_job_id}&page=1&page_size=1&sort_order=desc", expect=200
    )
    assert entry["captured_at"] == listed["captures"][0]["captured_at"], (
        f"dashboard captured_at out of sync: {entry}"
    )

    # ------------------------------------------------------------- camera wall
    # The wall lists every job, including unpinned ones, with its newest
    # snapshot identity and updates as new captures arrive. It is protected by
    # the same API auth as the rest of the API.
    status, _ = unauth.get("/api/jobs/wall", expect=401)
    status, wall = client.get("/api/jobs/wall", expect=200)
    wall_by_id = {job["id"]: job for job in wall}
    for job_id in (main_job_id, reserved["id"], dup_a["id"], dup_b["id"], unicode_job["id"]):
        assert job_id in wall_by_id, f"job {job_id} missing from the camera wall listing"
    assert wall_by_id[main_job_id]["capture_id"] == new_capture_id, (
        f"wall reports capture {wall_by_id[main_job_id]['capture_id']}, newest is {new_capture_id}"
    )
    assert wall_by_id[reserved["id"]]["capture_id"] is None, (
        f"a job with no snapshots reported one on the wall: {wall_by_id[reserved['id']]}"
    )
    assert wall_by_id[main_job_id]["slug"] == slug

    # The wall is sorted by camera name (case-insensitive).
    names = [job["name"] for job in wall]
    assert names == sorted(names, key=str.lower), f"wall listing is not sorted by name: {names}"

    status, _ = client.post(f"/api/jobs/{main_job_id}/capture", expect=200)
    wall_new_capture_id, _ = _newest_capture_on_disk(main_job_id)
    status, wall = client.get("/api/jobs/wall", expect=200)
    updated_wall_by_id = {job["id"]: job for job in wall}
    assert updated_wall_by_id[main_job_id]["capture_id"] == wall_new_capture_id, (
        f"wall did not pick up the new snapshot: {updated_wall_by_id[main_job_id]}"
    )

    # ------------------------------------------------------------- SPA safety
    # The snapshot route is registered ahead of the SPA catch-all, so the app's
    # own routes must still serve the shell rather than 401 or resolve to a job
    # image. Deliberately checked *without* an API key: the shell is not an
    # authenticated resource, so a key here would mask a regression.
    for spa_path in ("/jobs", "/storage", "/settings", "/captures", "/timelapses", "/wall"):
        status, body = unauth.request("GET", spa_path, raw=True)
        assert status == 200, f"SPA route {spa_path} broke: {status}"
        assert b"<html" in body.lower(), f"SPA route {spa_path} no longer serves the app shell"

    # An unknown single-segment path falls back to the shell rather than 404ing.
    status, body = unauth.request("GET", "/no-such-camera-anywhere", raw=True)
    assert status == 200 and b"<html" in body.lower(), (
        f"unknown paths no longer fall through to the SPA: {status}"
    )

    # ------------------------------------------------------------- renaming
    # The slug is a published, embeddable URL, so renaming a job must not
    # invalidate it — otherwise every <img> already pointing at it breaks.
    #
    # This job has no captures, so its slug URL answers 404. That distinction is
    # the signal: had the slug been regenerated on rename, the old path would no
    # longer match a job and would fall through to the SPA shell with 200 HTML
    # instead.
    original_slug = reserved["slug"]
    status, renamed = client.patch(
        f"/api/jobs/{reserved['id']}", json_body={"name": "Storage Renamed"}, expect=200
    )
    assert renamed["slug"] == original_slug, f"renaming changed the published slug: {renamed}"
    status, _ = client.request("GET", f"/{original_slug}", raw=True)
    assert status == 404, (
        f"the pre-rename slug stopped resolving to the job (got {status}) — "
        "renaming must not invalidate a published snapshot URL"
    )

    # --------------------------------------------------------------- teardown
    for job_id in (reserved["id"], dup_a["id"], dup_b["id"], unicode_job["id"]):
        client.delete(f"/api/jobs/{job_id}", expect=204)

    # Deleting a pinned job frees its slot rather than leaving the dashboard capped.
    assert _pinned_ids(client) == [main_job_id], (
        f"dashboard should only hold the shared job now: {_pinned_ids(client)}"
    )
    status, remaining = client.get(f"/api/jobs/{main_job_id}", expect=200)
    assert remaining["dashboard_enabled"] == 1, (
        f"the shared job should stay pinned for later scenarios: {remaining}"
    )