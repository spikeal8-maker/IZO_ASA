from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from test_phone_chat_catalog_availability import (
    LOCAL_MODEL_ID,
    PAID_MODEL_ID,
    _app,
    _counting_route,
    _deps,
    _payload,
)


def test_get_wrong_tariff_row_visible_but_send_still_denied(tmp_path, monkeypatch) -> None:
    async def catalog():
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0, "contextLength": 128000}]
    from app.api.routers import phone_chat
    provider_calls = []
    monkeypatch.setattr(phone_chat, "route_phone_chat", _counting_route(provider_calls))
    deps = _deps(tmp_path, catalog, tier="pro")
    async def key_status():
        return {"configured": True, "ok": True, "credits": {"ok": True, "calculated_balance": 2.0}}
    object.__setattr__(deps, "openrouter_picker_key_status", key_status)
    object.__setattr__(deps, "public_tariff_settings", lambda: {"pro": {"title": "Pro Studio"}})
    with TestClient(_app(deps)) as client:
        body = client.get("/api/phone/chat/models").json()
        rejected = client.post("/api/phone/chat", json=_payload("locked-model-attempt"))
    paid = next(item for item in body["models"] if item["id"] == PAID_MODEL_ID)
    assert paid["available"] is False and paid["requiredPlans"] == ["pro"] and paid["requiredPlanLabels"] == {"pro": "Pro Studio"}
    assert body["defaultModel"] == LOCAL_MODEL_ID and rejected.status_code == 400
    assert "недоступна на вашем тарифе" in rejected.json()["detail"]
    assert provider_calls == []


@pytest.mark.parametrize("key_ok,funds,limit", [(False, 4, None), (True, 0, None), (True, None, None), (True, 4, 0), (True, 4, -1), (True, 4, True)])
def test_tariff_locked_row_with_unconfirmed_supplier_is_hidden(tmp_path, key_ok, funds, limit):
    async def catalog():
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0}]
    async def key_status():
        return {"configured": True, "ok": key_ok, "data": {"limit_remaining": limit}, "credits": {"ok": True, "calculated_balance": funds}}
    deps = _deps(tmp_path, catalog, tier="pro")
    object.__setattr__(deps, "openrouter_picker_key_status", key_status)
    with TestClient(_app(deps)) as client:
        models = client.get("/api/phone/chat/models").json()["models"]
    assert all(row["id"] != PAID_MODEL_ID for row in models)


def test_slow_openrouter_tariff_ready_continues_after_catalog_timeout(tmp_path, monkeypatch):
    from threading import Event
    import time
    from app.api.routers import phone_chat

    release = Event()
    monkeypatch.setattr(phone_chat, "OPENROUTER_PICKER_WAIT_SECONDS", .01, raising=False)
    calls = {"remote": 0, "cancelled": False, "complete": False}
    async def catalog():
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0}]
    async def key_status():
        if not calls["complete"]:
            calls["remote"] += 1
            try:
                while not release.is_set():
                    await asyncio.sleep(.002)
            except asyncio.CancelledError:
                calls["cancelled"] = True
                raise
            calls["complete"] = True
        return {"configured": True, "ok": True, "credits": {"ok": True, "calculated_balance": 4.0}}
    deps = _deps(tmp_path, catalog, tier="pro")
    object.__setattr__(deps, "openrouter_picker_key_status", key_status)
    with TestClient(_app(deps)) as client:
        for _ in range(2):
            first = client.get("/api/phone/chat/models").json()
            assert first.get("modelsPending") is True
            assert first["defaultModel"] == LOCAL_MODEL_ID and all(row["id"] != PAID_MODEL_ID for row in first["models"])
        release.set()
        for _ in range(20):
            ready = client.get("/api/phone/chat/models").json()
            if not ready.get("modelsPending"):
                break
            time.sleep(.01)
    locked = next(item for item in ready["models"] if item["id"] == PAID_MODEL_ID)
    assert locked["available"] is False and locked["requiredPlans"] == ["pro"]
    assert calls == {"remote": 1, "cancelled": False, "complete": True}


def test_rotated_openrouter_key_never_reuses_old_positive_picker_probe(tmp_path, monkeypatch):
    from app.api.routers import phone_chat

    monkeypatch.setattr(phone_chat, "OPENROUTER_PICKER_WAIT_SECONDS", .02)
    key_state = {"tag": b"initial-fixture", "new_checks": 0}
    async def catalog():
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0}]
    async def key_status():
        if key_state["tag"] == b"initial-fixture":
            await asyncio.sleep(.2)
            return {"configured": True, "ok": True, "credits": {"ok": True, "calculated_balance": 4.0}}
        key_state["new_checks"] += 1
        return {"configured": True, "ok": False}
    deps = _deps(tmp_path, catalog, tier="pro")
    object.__setattr__(deps, "openrouter_picker_key_status", key_status)
    object.__setattr__(deps, "openrouter_picker_key_tag", lambda: key_state["tag"])
    with TestClient(_app(deps)) as client:
        assert client.get("/api/phone/chat/models").json().get("modelsPending") is True
        key_state["tag"] = b"rotated-fixture"
        result = client.get("/api/phone/chat/models").json()
    assert result.get("modelsPending") is not True
    assert all(row["id"] != PAID_MODEL_ID for row in result["models"])
    assert key_state["new_checks"] == 1

def test_picker_consumes_completed_same_key_result_before_reprobing(tmp_path, monkeypatch):
    from app.api.routers import phone_chat
    from threading import Event
    import time

    monkeypatch.setattr(phone_chat, "OPENROUTER_PICKER_WAIT_SECONDS", .01)
    release, finished = Event(), Event()
    reads = []
    async def catalog():
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0}]
    async def key_status():
        reads.append(1)
        if len(reads) == 1:
            while not release.is_set():
                await asyncio.sleep(.002)
            finished.set()
            return {"configured": True, "ok": True, "credits": {"ok": True, "calculated_balance": 7.0}}
        await asyncio.sleep(.1)
        return {"configured": True, "ok": False}
    deps = _deps(tmp_path, catalog, tier="pro")
    object.__setattr__(deps, "openrouter_picker_key_status", key_status)
    with TestClient(_app(deps)) as client:
        assert client.get("/api/phone/chat/models").json().get("modelsPending") is True
        release.set()
        assert finished.wait(.5)
        time.sleep(.025)
        fresh = client.get("/api/phone/chat/models").json()
    locked = next((row for row in fresh["models"] if row["id"] == PAID_MODEL_ID), None)
    assert locked is not None and locked["available"] is False
    assert fresh.get("modelsPending") is not True and reads == [1]

def test_picker_expires_completed_funding_evidence_at_a_bounded_ttl(tmp_path, monkeypatch):
    from app.api.routers import phone_chat
    import time

    monkeypatch.setattr(phone_chat, "_OPENROUTER_PICKER_FRESH_SECONDS", .05)
    reads = []
    async def catalog():
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0}]
    async def key_status():
        reads.append(1)
        return {"configured": True, "ok": len(reads) == 1, "credits": {"ok": True, "calculated_balance": 5.0}}
    deps = _deps(tmp_path, catalog, tier="pro")
    object.__setattr__(deps, "openrouter_picker_key_status", key_status)
    with TestClient(_app(deps)) as client:
        first = client.get("/api/phone/chat/models").json()
        assert next(row for row in first["models"] if row["id"] == PAID_MODEL_ID)["available"] is False
        time.sleep(.075)
        stale = client.get("/api/phone/chat/models").json()
    assert reads == [1, 1]
    assert all(row["id"] != PAID_MODEL_ID for row in stale["models"])
