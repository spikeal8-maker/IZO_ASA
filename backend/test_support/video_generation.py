"""Reusable synthetic video service and authenticated browser request fixture."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
from test_support.browser_origin import BROWSER_ORIGIN


MODEL = {
    "id": "video/test",
    "name": "Test Video",
    "description": "test",
    "modes": ["text_to_video", "image_to_video", "first_last_frame"],
    "supportedResolutions": ["720p"],
    "supportedAspectRatios": ["16:9", "9:16"],
    "supportedSizes": ["1280x720", "720x1280"],
    "supportedDurations": [4, 6],
    "supportedFrameImages": ["first_frame", "last_frame"],
    "generateAudio": True,
    "pricingSkus": {"duration_seconds_720p": 0.1},
}


@pytest.fixture
def video_api(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "video.sqlite3")
    monkeypatch.setattr(main, "MEDIA", tmp_path / "media")
    main.MEDIA.mkdir()
    monkeypatch.setattr(main, "TRUSTED_COOKIE_SECURE", False)
    monkeypatch.setattr(main, "worker_started", True)
    main.init_db()
    now = "2026-07-15T00:00:00+00:00"
    with main.db() as conn:
        conn.execute(
            "INSERT INTO users (id,internal_user_id,language,role,plan,token_balance,created_at,last_login_at) VALUES (?,?,?,?,?,?,?,?)",
            ("video-user", "video-internal", "ru", "admin", "business", 500, now, now),
        )
        conn.execute(
            "INSERT INTO auth_identities (id,internal_user_id,legacy_user_id,provider,provider_user_id,linked_at) VALUES (?,?,?,?,?,?)",
            ("video-identity", "video-internal", "video-user", "web_email", "video@test.local", now),
        )
    session = main.create_auth_session("video-internal", "video-user", provider="web_email", platform="web_desktop")

    async def catalog(force: bool = False):
        del force
        return [MODEL]

    async def exchange():
        return {"rate": 80.0, "source": "test"}

    async def poll(**_kwargs):
        return {"status": "pending", "progress": 10}

    async def key_status():
        return {"configured": True, "ok": True, "credits": {"ok": True, "calculated_balance": 8.0}}

    monkeypatch.setattr(main, "fetch_openrouter_key_status", key_status)
    monkeypatch.setattr(main, "_openrouter_picker_key_tag", lambda: str(tmp_path).encode())
    monkeypatch.setattr(main, "fetch_openrouter_video_catalog", catalog)
    monkeypatch.setattr(main, "fetch_usd_rub_rate", exchange)
    monkeypatch.setattr(main, "poll_openrouter_video", poll)
    monkeypatch.setattr(main, "openrouter_headers", lambda: {"Authorization": "Bearer test"})
    monkeypatch.setattr(main, "_saved_setting", lambda key: {"enabled": {"text_to_video": [MODEL["id"]], "image_to_video": [MODEL["id"]], "first_last_frame": [MODEL["id"]]}} if key == "openrouter_video_models" else {})
    client = TestClient(main.app)
    client.cookies.set("onenode_session", session["session_token"])
    # Browser-faithful: cookie-auth unsafe methods carry an allowlisted Origin
    # to pass the CSRF boundary (AUTH-LEGACY-001B).
    client.headers.update(BROWSER_ORIGIN)
    return client
