import main
from test_support.video_generation import MODEL, video_api

from app.services.video_pricing import visible_models


def test_video_tariff_lock_is_metadata_not_selectability():
    mode = "text_to_video"
    local, locked, admin, inactive = "provider/local", "provider/locked", "provider/admin", "provider/inactive"
    catalog = [{"id": name, "modes": [mode]} for name in (local, locked, admin, inactive)]
    config = {"published": [local, locked, admin, inactive], "enabled": {mode: [local, locked, admin]},
              "access": {mode: {"mini": [local], "pro": [locked, inactive], "admin": [admin]}}}
    def items(ready):
        return {row["id"]: row for row in visible_models(
            catalog, config, mode, "mini", False, public_plan_labels={"mini": "Mini", "pro": "Creator Pro", "admin": "Admin"},
            locked_preview_supplier_ready=ready,
        )}
    assert set(items(False)) == {local}
    rows = items(True)
    assert set(rows) == {local, locked} and rows[local]["available"] is True
    assert rows[locked]["available"] is False
    assert rows[locked]["requiredPlans"] == ["pro"]
    assert rows[locked]["requiredPlanLabels"] == {"pro": "Creator Pro"}


def test_video_picker_does_not_advertise_unverified_tier_upgrade(video_api, monkeypatch):
    unquoted = {**MODEL, "pricingSkus": {}}
    mode = "text_to_video"
    with main.db() as conn:
        conn.execute("UPDATE users SET role='user', plan='free' WHERE id='video-user'")
    saved = main._saved_setting

    def setting(key):
        if key == "openrouter_video_models":
            return {"published": [MODEL["id"]], "enabled": {mode: [MODEL["id"]]},
                    "access": {mode: {"pro": [MODEL["id"]]}}}
        return saved(key)

    async def catalog(force=False):
        return [MODEL]

    async def unverified_catalog(force=False):
        return [unquoted]

    monkeypatch.setattr(main, "_saved_setting", setting)
    monkeypatch.setattr(main, "fetch_openrouter_video_catalog", catalog)
    response = video_api.get("/api/video/config")
    assert response.status_code == 200
    items = {row["id"]: row for row in response.json()["modes"][mode]}
    assert items[MODEL["id"]]["available"] is False
    assert items[MODEL["id"]]["requiredPlans"] == ["pro"]

    monkeypatch.setattr(main, "fetch_openrouter_video_catalog", unverified_catalog)
    monkeypatch.setattr(main, "_openrouter_picker_key_tag", lambda: b"rotated-fixture")
    response = video_api.get("/api/video/config")
    assert response.status_code == 200
    assert MODEL["id"] not in {row["id"] for row in response.json()["modes"][mode]}


def test_video_picker_hides_a_catalogue_with_unconfirmed_conversion(video_api, monkeypatch):
    async def no_rate():
        return {}

    monkeypatch.setattr(main, "fetch_usd_rub_rate", no_rate)
    response = video_api.get("/api/video/config")
    assert response.status_code == 200
    assert MODEL["id"] not in {row["id"] for row in response.json()["modes"]["text_to_video"]}


def test_video_recovers_one_slow_healthy_probe_after_early_local_response(video_api, monkeypatch):
    import asyncio
    import httpx
    from app.api.routers import phone_chat

    monkeypatch.setattr(phone_chat, "OPENROUTER_PICKER_WAIT_SECONDS", 0.02)

    async def verify():
        release = asyncio.Event()
        supplier_calls = []

        async def key():
            supplier_calls.append("health")
            await release.wait()
            return {"configured": True, "ok": True, "credits": {"ok": True, "calculated_balance": 9}}

        monkeypatch.setattr(main, "fetch_openrouter_key_status", key)
        transport = httpx.ASGITransport(app=main.app)
        session = video_api.cookies.get("onenode_session")
        assert session  # HTTPX and httpx2 cookie containers are not interchangeable.
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver", cookies={"onenode_session": session}) as client:
            first = (await client.get("/api/video/config")).json()
            assert first["providerCataloguePending"] is True
            assert not any(row["id"] == MODEL["id"] for row in first["modes"]["text_to_video"])
            release.set()
            second = (await client.get("/api/video/config")).json()
            assert second["providerCataloguePending"] is False
            assert any(row["id"] == MODEL["id"] for row in second["modes"]["text_to_video"])
            assert supplier_calls == ["health"]

    asyncio.run(verify())


def test_video_recovers_persisted_transient_after_verified_read_but_stays_hard_blocked(video_api, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.services import openrouter_availability as availability

    calls = []

    async def key(force=False):
        calls.append(("key", force))
        with main.db() as conn:
            return availability.attach_to_key_status(
                {"configured": True, "ok": True, "credits": {"ok": True, "calculated_balance": 9}},
                availability.load_snapshot(conn),
            )

    async def catalog(force=False):
        calls.append(("catalog", force))
        return [MODEL]

    monkeypatch.setattr(main, "fetch_openrouter_key_status", key)
    monkeypatch.setattr(main, "fetch_openrouter_video_catalog", catalog)
    # First response represents a real 503 in the generation runtime, not a balance error.
    failed_at = (datetime.now(timezone.utc) - timedelta(seconds=40)).isoformat()
    with main.db() as conn:
        availability.record_failure(conn, 503, now=failed_at)
    configured = video_api.get("/api/video/config").json()
    assert MODEL["id"] in {row["id"] for row in configured["modes"]["text_to_video"]}
    assert calls == [("key", True), ("catalog", True)]
    with main.db() as conn:
        observed = availability.load_snapshot(conn)
        assert observed["state"] == "metadata_ready" and not observed["ready"]
        availability.record_failure(conn, 402, now=failed_at)
    monkeypatch.setattr(main, "_openrouter_picker_key_tag", lambda: b"another-fixture-key")
    hidden = video_api.get("/api/video/config").json()
    assert MODEL["id"] not in {row["id"] for row in hidden["modes"]["text_to_video"]}
    assert calls == [("key", True), ("catalog", True)]
