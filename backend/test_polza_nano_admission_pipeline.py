"""Nano Banana's isolated admin-to-generation admission and billing fence."""

import asyncio
from decimal import Decimal
import json

import pytest

from app.integrations.polza import PolzaTransportError
from test_polza_image_runtime import Fake


def test_nano_banana_route_flag_policy_and_single_reservation(monkeypatch):
    from datetime import datetime, timezone
    import stat
    from types import SimpleNamespace
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    import main
    from app.services import polza_image_runtime as media
    from app.services.polza_image_quote import (NANO_BANANA_ID, image_policy_key,
                                                supplier_image_quote)
    from test_polza_image_quote import BASE_MODEL, BASE_POLICY, CATALOG_SETTINGS_KEY

    nano = BASE_MODEL | {"id": NANO_BANANA_ID,
                         "upstreamId": NANO_BANANA_ID.removeprefix("polza:"),
                         "quotedUnits": [{"unit": "per_request", "amount": "2.90"}]}
    policy = BASE_POLICY | {"retailRub": "4.84", "enabled": False}
    main.init_db()
    snap = {"revision": 4, "lastError": None, "fetchedAt": datetime.now(timezone.utc).isoformat(),
            "rows": [nano]}
    with main.db() as conn:
        conn.execute("INSERT INTO users (id,plan,language,role,token_balance,created_at,last_login_at) VALUES"
                     " ('owner','mini','ru','user',100,datetime('now'),datetime('now')),"
                     " ('stranger','pro','ru','user',100,datetime('now'),datetime('now'))")
        conn.execute("INSERT INTO admin_settings (key,value_json,updated_at) VALUES (?,?,datetime('now'))",
                     (image_policy_key(NANO_BANANA_ID), json.dumps(policy)))
        conn.execute("INSERT INTO admin_settings (key,value_json,updated_at) VALUES (?,?,datetime('now'))",
                     (CATALOG_SETTINGS_KEY, json.dumps(snap)))

    trusted = {"legacy_user_id": "owner", "internal_user_id": "owner", "platform": "web"}
    monkeypatch.setattr(main, "resolve_trusted_user", lambda _request: trusted)
    monkeypatch.setattr(main, "require_generation_social_verification", lambda *args: None)
    monkeypatch.setattr(main, "expire_paid_plan_if_needed", lambda *_: None)
    monkeypatch.setattr(main, "ensure_rate_limit", lambda *_: None)
    monkeypatch.setattr(main, "record_event_log", lambda *a, **k: None)
    monkeypatch.setattr(main, "get_tariff_config",
                        lambda *_: {name: {"allowed_resolutions": [main.resolution_id_for_size(1024, 1024)],
                                           "daily_tokens": 400, "gallery_slots": 20,
                                           "title": f"ИЗО {name}"} for name in main.PLAN_ORDER})
    monkeypatch.setattr(main, "queue", asyncio.Queue())
    monkeypatch.setattr(main, "polza_image_queue", asyncio.Queue())
    monkeypatch.setattr(main, "jobs", {})
    monkeypatch.setattr(main, "images", {})
    monkeypatch.setattr(main, "_worker_gallery_quota", lambda *_: {"gallery_full": False})
    monkeypatch.setattr(main, "optimize_gallery_storage_for_user", lambda *a, **k: None)
    monkeypatch.setattr(main, "_reconcile_tariff_state", lambda *a, **k: None, raising=False)

    fake = Fake(cost=Decimal("2.90"))
    real_stat = media.os.stat
    def fixture_stat(path, *args, **kwargs):
        return SimpleNamespace(st_mode=stat.S_IFSOCK) if str(path) == media.SOCKET_PATH else real_stat(path, *args, **kwargs)
    monkeypatch.setenv(media.SOCKET_ENV, media.SOCKET_PATH)
    monkeypatch.setattr(media.os, "stat", fixture_stat)
    monkeypatch.setattr(media, "PolzaImagePrivateTransport", lambda **_: fake)
    health = {"key": "fixture-pza-image-1", "available": "2.90"}
    async def fake_health(_):
        return {"verified": True, "keyUsageRub": {"limit_remaining": None},
                "balanceRub": {"amount": health["available"], "available": health["available"]}}
    monkeypatch.setattr(media, "check_polza_key", fake_health)
    monkeypatch.setattr(main.OPENROUTER_SECRET_STORE, "get", lambda _name: health["key"])

    def admin_client():
        from app.api.routers.polza_admin import create_polza_admin_router
        deps = SimpleNamespace(db=main.db,
                               require_admin=lambda request: {"internal_user_id": "owner"}
                               if request.headers.get("authorization") == "Test admin"
                               else (_ for _ in ()).throw(HTTPException(403, "ADMIN_REQUIRED")),
                               secret_get=lambda _n: "", secret_set=lambda *a: None,
                               secret_delete=lambda _n: None, record_audit=lambda *a, **k: None,
                               openrouter_economy_settings=lambda: {"tokenRub": "0.5"})
        app = FastAPI()
        app.include_router(create_polza_admin_router(deps, fake_health), prefix="/api/admin")
        return TestClient(app)

    admin = admin_client()
    admin.headers.update({"Authorization": "Test admin"})

    payload = {"provider": "polza", "mode": "text_to_image", "prompt": "Green square",
               "modelProfile": NANO_BANANA_ID}
    preview = {"X-IZO-Image-Quote-Only": "1"}
    client = TestClient(main.app)
    params = {"model": NANO_BANANA_ID}
    monkeypatch.delenv("IZO_POLZA_NANO_BANANA_QA_OWNER", raising=False)
    monkeypatch.delenv("IZO_POLZA_NANO_BANANA_ADMISSION_ENABLED", raising=False)
    monkeypatch.delenv("IZO_POLZA_IMAGE_ADMISSION_ENABLED", raising=False)
    POLICY_PATH = "/api/admin/polza/image-policy"
    # (1) Route flag off: the admin "На сайте" enable is refused and the offer stays closed.
    state = admin.get(POLICY_PATH, params=params).json()
    assert state["routeReady"] is False
    body = {"revision": state["revision"],
            "policy": {"enabled": True, "plans": ["mini", "plus"], "retailRub": "4.84"}}
    refused = admin.put(POLICY_PATH, params=params, json=body)
    assert refused.status_code == 503 and refused.json()["detail"] == "POLZA_IMAGE_ROUTE_DISABLED"
    with main.db() as conn:
        assert json.loads(conn.execute("SELECT value_json FROM admin_settings WHERE key=?",
                                       (image_policy_key(NANO_BANANA_ID),)).fetchone()[0])["enabled"] is False
    assert client.post("/api/generate", json=payload, headers=preview).status_code == 503
    assert main.polza_image_queue.empty() and not fake.calls
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM token_ledger").fetchone()[0] == 0

    # Both route flags on: admin enable succeeds and the route is ready.
    monkeypatch.setenv("IZO_POLZA_IMAGE_ADMISSION_ENABLED", "1")
    monkeypatch.setenv("IZO_POLZA_NANO_BANANA_ADMISSION_ENABLED", "1")
    state = admin.get(POLICY_PATH, params=params).json()
    assert state["routeReady"] is True and state["supplierRub"] == "2.90"
    accepted_policy = admin.put(POLICY_PATH, params=params,
                                json={"revision": state["revision"], "policy": {
                                    "enabled": True, "plans": ["mini", "plus"], "retailRub": "4.84"}})
    assert accepted_policy.status_code == 200, accepted_policy.text
    assert accepted_policy.json()["policy"]["enabled"] is True
    assert admin.get(POLICY_PATH, params=params).json()["routeReady"] is True
    with main.db() as conn:
        assert json.loads(conn.execute("SELECT value_json FROM admin_settings WHERE key=?",
                                       (image_policy_key(NANO_BANANA_ID),)).fetchone()[0])["enabled"] is True

    quote = client.post("/api/generate", json=payload, headers=preview)
    assert quote.status_code == 200, quote.text
    data = quote.json()
    assert data["model"] == NANO_BANANA_ID and data["priceRub"] == "4.84" and data["tokens"] == 10
    assert not fake.calls
    # The real transport constructor rejects malformed keys before doing IO.
    from app.integrations.polza_media import PolzaImagePrivateTransport as RealTransport
    with pytest.raises(PolzaTransportError):
        RealTransport(api_key="sk-not-a-polza-key", model=NANO_BANANA_ID.removeprefix("polza:"))

    # (3) A plan outside the policy is plan_locked and cannot submit.
    trusted["legacy_user_id"] = trusted["internal_user_id"] = "stranger"
    locked = client.post("/api/generate", json=payload, headers=preview)
    assert locked.status_code == 200 and locked.json()["availability"] == "plan_locked"
    locked_body = {"Idempotency-Key": "tests-only-locked", "X-IZO-Image-Quote": data["quote"]}
    assert client.post("/api/generate", json=payload, headers=locked_body).status_code == 503
    trusted["legacy_user_id"] = trusted["internal_user_id"] = "owner"
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM token_ledger").fetchone()[0] == 0

    # (2) Mini plan with a policy that allows it: correct model and exactly one reservation.
    first = client.post("/api/generate", json=payload,
                        headers={"Idempotency-Key": "tests-only-nano", "X-IZO-Image-Quote": data["quote"]})
    assert first.status_code == 200, first.text
    job_id = first.json()["id"]
    assert client.post("/api/generate", json=payload, headers={
        "Idempotency-Key": "tests-only-nano", "X-IZO-Image-Quote": data["quote"]}).json()["id"] == job_id
    with main.db() as conn:
        rows = conn.execute("SELECT delta, meta_json FROM token_ledger WHERE user_id='owner'").fetchall()
    assert len(rows) == 1 and rows[0][0] == -10
    billing = json.loads(rows[0][1])["billing"]
    assert billing["model_id"] == NANO_BANANA_ID and billing["quote_rub"] == "2.9"
    assert main.polza_image_queue.qsize() == 1 and not fake.calls

    # (4) Prove QA-owner isolation independently of plan or another account's quote.
    with main.db() as conn:
        conn.execute("UPDATE users SET plan='plus' WHERE id='stranger'")
    trusted["legacy_user_id"] = trusted["internal_user_id"] = "stranger"
    allowed = client.post("/api/generate", json=payload, headers=preview)
    assert allowed.status_code == 200 and allowed.json()["model"] == NANO_BANANA_ID
    other_quote = allowed.json()["quote"]
    assert other_quote != data["quote"]
    monkeypatch.setenv("IZO_POLZA_NANO_BANANA_QA_OWNER", "owner")
    assert client.post("/api/generate", json=payload, headers=preview).status_code == 503
    assert client.post("/api/generate", json=payload, headers={
        "Idempotency-Key": "tests-only-stranger", "X-IZO-Image-Quote": other_quote}).status_code == 503
    trusted["legacy_user_id"] = trusted["internal_user_id"] = "owner"
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM token_ledger WHERE user_id='stranger'").fetchone()[0] == 0

    # (5) Unknown supplier price (conditional catalogue row) stays closed without billing.
    conditional = snap | {"rows": [nano | {"pricingConditional": True}]}
    with main.db() as conn:
        conn.execute("UPDATE admin_settings SET value_json=? WHERE key=?",
                     (json.dumps(conditional), CATALOG_SETTINGS_KEY))
    assert client.post("/api/generate", json=payload, headers=preview).status_code == 503
    assert client.post("/api/generate", json=payload, headers={
        "Idempotency-Key": "tests-only-stale-price", "X-IZO-Image-Quote": data["quote"]}).status_code == 503
    health.update(key="fixture-pza-image-2", available="0")
    with main.db() as conn:
        conn.execute("UPDATE admin_settings SET value_json=? WHERE key=?", (json.dumps(snap), CATALOG_SETTINGS_KEY))
    # The same model, quote and eligible account cannot enqueue when the supplier is unfunded.
    assert client.post("/api/generate", json=payload, headers=preview).status_code == 503
    assert client.post("/api/generate", json=payload, headers={
        "Idempotency-Key": "tests-only-nano-unfunded", "X-IZO-Image-Quote": data["quote"]}).status_code == 503
    assert main.polza_image_queue.qsize() == 1 and not fake.calls
    health.update(key="fixture-pza-image-3", available="2.90")
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM token_ledger").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM generation_refunds").fetchone()[0] == 0
        assert supplier_image_quote(conn, model_id=NANO_BANANA_ID)[0] == Decimal("2.90")
