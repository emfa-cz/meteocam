"""Notification channels: ntfy request building, filtering and dispatch."""
import json

from backend.database import get_db
from backend.services import notifications, webhook


class FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_ntfy_request_headers_and_url(monkeypatch):
    captured = {}

    def fake_urlopen(req, timeout=10):
        captured["url"] = req.full_url
        captured["body"] = req.data.decode()
        captured["title"] = req.get_header("Title")
        captured["priority"] = req.get_header("Priority")
        captured["auth"] = req.get_header("Authorization")
        return FakeResponse()

    monkeypatch.setattr(notifications.urllib.request, "urlopen", fake_urlopen)

    ok, result = notifications._ntfy_request(
        "https://ntfy.example.com/", "my-topic", "tok123",
        "Body text", "Alert Title", "high",
    )

    assert ok and "200" in result
    assert captured["url"] == "https://ntfy.example.com/my-topic"
    assert captured["body"] == "Body text"
    assert captured["title"] == "Alert Title"
    assert captured["priority"] == "high"
    assert captured["auth"] == "Bearer tok123"


def test_ntfy_request_non_ascii_title_moves_into_body(monkeypatch):
    captured = {}

    def fake_urlopen(req, timeout=10):
        captured["title"] = req.get_header("Title")
        captured["body"] = req.data.decode()
        return FakeResponse()

    monkeypatch.setattr(notifications.urllib.request, "urlopen", fake_urlopen)
    notifications._ntfy_request("https://ntfy.sh", "t", "", "msg", "Předpověď", "")

    assert captured["title"] is None
    assert captured["body"].startswith("Předpověď")


def test_event_allowed_filter(isolated_db):
    assert notifications._event_allowed("warning")  # empty filter = everything

    with get_db() as conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES ('webhook_events', ?, '')",
            ("warning,stale_capture",),
        )

    assert notifications._event_allowed("warning")
    assert notifications._event_allowed("stale_capture")
    assert not notifications._event_allowed("auto_build_complete")


def test_send_ntfy_skips_when_disabled(monkeypatch):
    called = []
    monkeypatch.setattr(
        notifications.urllib.request, "urlopen",
        lambda req, timeout=10: called.append(req) or FakeResponse(),
    )

    notifications._send_ntfy_sync("warning", "Job", 3, "boom", "")

    assert called == [], "disabled ntfy must not make any request"


def test_event_message_catalogue():
    title, message = webhook.build_event_message("stale_capture", "Sky cam", detail="90 minutes")
    assert title == "Stale Capture: Sky cam"
    assert "90 minutes" in message

    title, message = webhook.build_event_message("auto_build_failed", "Sky cam")
    assert "failed" in message.lower()

    title, message = webhook.build_event_message("video_build_completed", "Sky cam",
                                                 detail="\u201cNight reel\u201d")
    assert "Night reel" in message

    title, message = webhook.build_event_message("warning", "Sky cam", failure_count=5,
                                                 error_message="timeout")
    assert "5" in message and "timeout" in message
