"""
Snapshot retention + daily time-of-day auto-build configuration.

Covers the API contract for both features:
  - PATCH /api/jobs/{id} persists auto_build_time and retention_days
  - GET  /api/jobs/{id}/retention reports the window and expired count
  - POST /api/jobs/{id}/retention/purge deletes only expired snapshots and
    never touches favourites
  - an invalid HH:MM build time is rejected with 422

Note: the automatic once-a-day sweep and the wall-clock auto-build trigger are
timing-dependent and are covered by the backend unit suite; this scenario
verifies the configuration contract and the manual purge endpoint.

Runs before `cleanup` (which deletes the shared job) and restores the job to
its default configuration on the way out.
"""
import os
from datetime import datetime, timedelta, timezone


def _list_captures(client, job_id):
    status, body = client.get(f"/api/captures/?job_id={job_id}&page_size=100", expect=200)
    return body["captures"]


def run(ctx):
    client = ctx["client"]
    job_id = ctx["job_id"]

    # ---- defaults: retention off, interval-based auto-build ---------------
    status, job = client.get(f"/api/jobs/{job_id}", expect=200)
    assert job.get("retention_days", 0) == 0, f"retention should default to 0: {job}"
    assert job.get("auto_build_time") is None, f"auto_build_time should default to null: {job}"

    status, retention = client.get(f"/api/jobs/{job_id}/retention", expect=200)
    assert retention["enabled"] is False, retention
    assert retention["expired_count"] == 0, retention

    # ---- configure a daily build time + a 3 day retention window ----------
    status, job = client.patch(f"/api/jobs/{job_id}", json_body={
        "auto_build_enabled": True,
        "auto_build_time": "23:15",
        "retention_days": 3,
    }, expect=200)
    assert job["auto_build_time"] == "23:15", f"auto_build_time not persisted: {job}"
    assert job["retention_days"] == 3, f"retention_days not persisted: {job}"
    # A time-of-day build pins the next build to a specific wall-clock moment
    assert job.get("next_auto_build_at"), f"expected a next auto-build time: {job}"
    assert "23:15" in job["next_auto_build_at"], \
        f"next auto-build should land on 23:15, got: {job['next_auto_build_at']}"

    # ---- rejects a malformed build time -----------------------------------
    status, body = client.patch(f"/api/jobs/{job_id}", json_body={"auto_build_time": "25:99"})
    assert status == 422, f"expected 422 for an invalid HH:MM time, got {status}: {body}"

    # ---- retention status reflects the window ------------------------------
    status, retention = client.get(f"/api/jobs/{job_id}/retention", expect=200)
    assert retention["enabled"] is True, retention
    assert retention["retention_days"] == 3, retention
    assert retention["cutoff"], retention

    # ---- protect one existing capture as a favourite ----------------------
    captures = _list_captures(client, job_id)
    assert captures, "expected at least one capture on the shared e2e job"
    favourite_id = captures[0]["id"]
    status, fav = client.post("/api/captures/favorite",
                              json_body={"ids": [favourite_id], "is_favorite": True}, expect=200)
    assert fav["updated"] == 1, fav

    # ---- register a capture dated outside the retention window -------------
    # Done through the maintenance import endpoint so the row carries a
    # captured_at from 10 days ago without touching the filesystem layout.
    backdated_abs = os.path.join("/captures", ctx["job_capture_path"], "backdated_retention_test.jpg")
    if not os.path.exists(backdated_abs):
        with open(backdated_abs, "wb") as f:
            f.write(b"not-a-real-jpeg")
    backdated_time = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()

    status, imported = client.post(f"/api/jobs/{job_id}/maintenance/import", json_body={
        "orphaned_files": [{
            "file_path": backdated_abs,
            "file_size": os.path.getsize(backdated_abs),
            "captured_at": backdated_time,
        }],
    }, expect=200)
    assert imported["imported_count"] == 1, f"backdated capture not imported: {imported}"

    status, retention = client.get(f"/api/jobs/{job_id}/retention", expect=200)
    assert retention["expired_count"] >= 1, f"backdated capture should be expired: {retention}"
    assert retention["favorites_protected"] >= 1, retention

    # ---- purge now: the expired one goes, the favourite survives -----------
    status, result = client.post(f"/api/jobs/{job_id}/retention/purge", expect=200)
    assert result["deleted"] >= 1, result
    assert result["bytes_freed"] > 0, result
    assert not os.path.exists(backdated_abs), "expired capture file should be deleted"

    remaining = _list_captures(client, job_id)
    remaining_ids = {c["id"] for c in remaining}
    assert favourite_id in remaining_ids, "favourite capture must survive retention purge"
    assert not any(c["file_path"].endswith("backdated_retention_test.jpg") for c in remaining), \
        "expired capture row should be removed"

    # ---- reset so later scenarios see a clean job -------------------------
    client.patch(f"/api/jobs/{job_id}", json_body={
        "auto_build_enabled": False,
        "auto_build_time": None,
        "retention_days": 0,
    }, expect=200)
    client.post("/api/captures/favorite",
                json_body={"ids": [favourite_id], "is_favorite": False}, expect=200)

    status, retention = client.get(f"/api/jobs/{job_id}/retention", expect=200)
    assert retention["enabled"] is False, retention