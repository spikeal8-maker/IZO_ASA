"""Small bootstrap checks. The public platforms contract lives in test_public_status_redaction.py."""

from functools import partial

import httpx
import pytest
from fastapi.testclient import TestClient

import main


@pytest.fixture
def offline_catalog(monkeypatch):
    attempted = []

    def unavailable(request: httpx.Request) -> httpx.Response:
        attempted.append(request.url.path)
        return httpx.Response(503, json={"error": "offline test catalog"})

    transport = httpx.MockTransport(unavailable)
    for name in (
        "integration_fetch_flux_klein_config",
        "integration_fetch_comfyui_models",
        "integration_fetch_flux_bgremoval_models",
    ):
        monkeypatch.setattr(main, name, partial(getattr(main, name), transport=transport))

    yield
    # The real route and client went through the in-process HTTP transport once.
    assert sorted(attempted) == [
        "/flux_klein/bgremoval_models", "/flux_klein/config", "/flux_klein/models",
    ]


def test_web_bootstrap_starts_with_migrated_database(offline_catalog, monkeypatch):
    for name in ("BOT_UPDATES_MODE", "BOT_MODE", "MAX_UPDATES_MODE"):
        monkeypatch.setattr(main, name, "disabled")
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET", "MAX_BOT_TOKEN", "MAX_WEBHOOK_SECRET"):
        monkeypatch.setattr(main, name, "")

    assert not main.DB_PATH.exists()
    with TestClient(main.app) as client:
        response = client.post("/api/app/bootstrap", json={"platform": "web", "language": "ru"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["features"]["database"] is True
    assert payload["fluxKleinConfig"]["ok"] is False
    assert payload["models"]["ok"] is False
    assert payload["bgRemovalModels"]["ok"] is False


@pytest.mark.parametrize(
    ("platform", "user_id", "expected_platform", "expected_id"),
    [("telegram", "42", "web", "web_42"), ("max", "99", "max", "max_99")],
    ids=["telegram", "max"],
)
def test_bootstrap_legacy_identity(offline_catalog, platform, user_id, expected_platform, expected_id):
    # Identity behavior needs a database, not background workers/lifespan.
    main.init_db()
    client = TestClient(main.app)
    try:
        response = client.post(
            "/api/app/bootstrap",
            json={"platform": platform, "userId": user_id, "username": f"{platform}_user",
                  "firstName": platform.title(), "language": "ru"},
        )
    finally:
        client.close()

    assert response.status_code == 200
    payload = response.json()
    assert payload["platform"] == expected_platform
    assert payload["user"]["id"] == expected_id
