from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routers.phone_chat import PhoneChatDependencies, create_phone_chat_router
from app.database import PHONE_CHAT_REQUEST_LIFECYCLE_SCHEMA_SQL
from app.services import chat_request_lifecycle, openrouter_availability

PAID_MODEL_ID = "provider/paid-model"
LOCAL_MODEL_ID = "local:izo-chat"

def _database(path) -> None:
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE users (id TEXT PRIMARY KEY, internal_user_id TEXT,
              plan TEXT NOT NULL DEFAULT 'mini', role TEXT NOT NULL DEFAULT 'user',
              token_balance INTEGER NOT NULL, daily_tokens_used INTEGER NOT NULL DEFAULT 0,
              last_daily_reset TEXT, tokens_used INTEGER NOT NULL DEFAULT 0, last_seen_at TEXT);
            CREATE TABLE token_ledger (id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
              delta INTEGER NOT NULL, reason TEXT NOT NULL, meta_json TEXT, created_at TEXT NOT NULL);
            """
        )
        conn.execute("INSERT INTO users (id, token_balance) VALUES (?, 100)", ("user-1",))
        conn.executescript(PHONE_CHAT_REQUEST_LIFECYCLE_SCHEMA_SQL)

def _connect(path):
    def connect() -> sqlite3.Connection:
        conn = sqlite3.connect(path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn
    return connect

def _lifecycle(path) -> chat_request_lifecycle.ChatRequestLifecycle:
    return chat_request_lifecycle.ChatRequestLifecycle(
        connect=_connect(path),
        get_tariffs=lambda _conn: {"mini": {"daily_tokens": 25}},
        reconcile_tariff=lambda *_args, **_kwargs: None,
    )

def _app(deps: PhoneChatDependencies) -> FastAPI:
    app = FastAPI()
    app.include_router(create_phone_chat_router(deps))
    return app

def _payload(request_id: str, model_id: str = PAID_MODEL_ID) -> dict:
    return {"messages": [{"role": "user", "content": "Привет"}], "modelId": model_id, "requestId": request_id, "toolChoice": "auto"}

def _deps(tmp_path, catalog_fn, *, usage_billing=True, tier="mini", default_model=PAID_MODEL_ID) -> PhoneChatDependencies:
    path = tmp_path / "catalog.sqlite3"
    _database(path)
    return PhoneChatDependencies(
        require_trusted_user=lambda _request: {"legacy_user_id": "user-1", "internal_user_id": "internal-1"},
        assistant_models_config=lambda: {"chat": {
            "enabled": True, "localEnabled": True, "defaultModel": default_model,
            "publishedApiModels": [PAID_MODEL_ID], "enabledApiModels": [PAID_MODEL_ID],
            "apiTierAccess": {tier: [PAID_MODEL_ID]}, "usageBillingEnabled": usage_billing,
        }},
        openrouter_headers=lambda: {},
        record_openrouter_availability=lambda _status: None,
        record_event=lambda *args, **kwargs: None,
        openrouter_text_models=catalog_fn,
        request_lifecycle=_lifecycle(path),
        connect_db=_connect(path),
        usd_rub_snapshot=lambda: {"rate": 80.0},
        openrouter_economy=lambda: {"usdFeePercent": 30, "minMarginPercent": 50, "tokenRub": 5},
    )

@pytest.mark.parametrize("catalog_rows", [
    pytest.param([], id="empty-catalog"),
    pytest.param([{"id": PAID_MODEL_ID, "inputPerMillionUsd": None, "outputPerMillionUsd": 2.0}], id="null-input-price"),
    pytest.param([{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": None}], id="null-output-price"),
    pytest.param([{"id": PAID_MODEL_ID, "inputPerMillionUsd": -1.0, "outputPerMillionUsd": 2.0}], id="negative-input-price"),
    pytest.param([{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": -2.0}], id="negative-output-price"),
    pytest.param([{"id": PAID_MODEL_ID, "inputPerMillionUsd": float("inf"), "outputPerMillionUsd": 2.0}], id="inf-input-price"),
    pytest.param([{"id": PAID_MODEL_ID, "inputPerMillionUsd": float("nan"), "outputPerMillionUsd": 2.0}], id="nan-input-price"),
    pytest.param([{"id": PAID_MODEL_ID, "inputPerMillionUsd": True, "outputPerMillionUsd": 2.0}], id="bool-price"),
    pytest.param([{"id": PAID_MODEL_ID, "inputPerMillionUsd": "1.0", "outputPerMillionUsd": 2.0}], id="string-price"),
    pytest.param([{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": "oops"}], id="malformed-string-price"),
    pytest.param([{"name": "No id", "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0}], id="missing-id"),
])
def test_get_invalid_price_row_absent(tmp_path, catalog_rows) -> None:
    async def catalog():
        return catalog_rows
    with TestClient(_app(_deps(tmp_path, catalog))) as client:
        body = client.get("/api/phone/chat/models").json()
    assert next((item for item in body["models"] if item["id"] == PAID_MODEL_ID), None) is None

def test_get_catalog_exception_row_absent(tmp_path) -> None:
    async def failing_catalog():
        raise ConnectionError("OpenRouter unreachable")
    with TestClient(_app(_deps(tmp_path, failing_catalog))) as client:
        body = client.get("/api/phone/chat/models").json()
    assert next((item for item in body["models"] if item["id"] == PAID_MODEL_ID), None) is None
    assert next(item for item in body["models"] if item["id"] == LOCAL_MODEL_ID)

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


@pytest.mark.parametrize("input_price,output_price", [(0, 0), (0.5, 1.5), (1.0, 2.0)], ids=["zero", "positive", "standard"])
def test_get_valid_price_row_present(tmp_path, input_price, output_price) -> None:
    async def catalog():
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": input_price, "outputPerMillionUsd": output_price, "contextLength": 128000}]
    with TestClient(_app(_deps(tmp_path, catalog))) as client:
        body = client.get("/api/phone/chat/models").json()
    paid = next(item for item in body["models"] if item["id"] == PAID_MODEL_ID)
    assert paid["available"] is True
    assert paid["inputPerMillionUsd"] == input_price
    assert paid["outputPerMillionUsd"] == output_price

def test_get_no_catalog_fetch_without_eligible_id(tmp_path) -> None:
    fetches = [0]
    async def counting_catalog():
        fetches[0] += 1
        return []
    deps = _deps(tmp_path, counting_catalog, tier="admin", default_model=LOCAL_MODEL_ID)
    with TestClient(_app(deps)) as client:
        body = client.get("/api/phone/chat/models").json()
    assert fetches[0] == 0
    assert next(item for item in body["models"] if item["id"] == LOCAL_MODEL_ID)

def _counting_route(provider_calls: list[int]):
    async def mock_route(*_args, **_kwargs):
        provider_calls.append(1)
        return "Ответ", {"usage": {"cost": 0.001}}, "api", PAID_MODEL_ID, PAID_MODEL_ID, 1.0, "main"
    return mock_route

@pytest.mark.parametrize("catalog_rows,usage_billing", [
    pytest.param([], True, id="empty-catalog-billing-on"),
    pytest.param([], False, id="empty-catalog-billing-off"),
    pytest.param([{"id": PAID_MODEL_ID, "inputPerMillionUsd": -5.0, "outputPerMillionUsd": 2.0}], True, id="negative-price"),
])
def test_post_invalid_catalog_blocks_before_provider(tmp_path, monkeypatch, catalog_rows, usage_billing) -> None:
    from app.api.routers import phone_chat
    provider_calls: list[int] = []
    monkeypatch.setattr(phone_chat, "route_phone_chat", _counting_route(provider_calls))
    async def catalog():
        return catalog_rows
    with TestClient(_app(_deps(tmp_path, catalog, usage_billing=usage_billing))) as client:
        response = client.post("/api/phone/chat", json=_payload("request-blocked-1"))
    assert response.status_code == 503
    assert provider_calls == []

def test_post_valid_price_dispatches_and_replays(tmp_path, monkeypatch) -> None:
    from app.api.routers import phone_chat
    provider_calls: list[int] = []
    monkeypatch.setattr(phone_chat, "route_phone_chat", _counting_route(provider_calls))
    state = {"up": True}
    fetches = [0]
    async def toggle_catalog():
        fetches[0] += 1
        if not state["up"]:
            raise ConnectionError("catalog down")
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0, "contextLength": 128000}]
    with TestClient(_app(_deps(tmp_path, toggle_catalog))) as client:
        first = client.post("/api/phone/chat", json=_payload("request-valid-1"))
        assert first.status_code == 200
        assert first.json()["chargedTokens"] > 0
        state["up"] = False
        second = client.post("/api/phone/chat", json=_payload("request-valid-1"))
    assert second.status_code == 200
    assert second.json() == first.json()
    assert len(provider_calls) == 1  # Provider called once
    assert fetches[0] == 1  # Catalog fetched once (replay bypasses catalog check)

def test_provider_failure_overrides_warm_catalog_before_reservation(tmp_path, monkeypatch):
    from app.api.routers import phone_chat
    calls: list[int] = []
    monkeypatch.setattr(phone_chat, "route_phone_chat", _counting_route(calls))
    async def warm_catalog():
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0}]
    deps = _deps(tmp_path, warm_catalog, usage_billing=False)
    with deps.connect_db() as conn:
        conn.execute("CREATE TABLE admin_settings (key TEXT PRIMARY KEY, value_json TEXT, updated_at TEXT)")
        openrouter_availability.record_failure(conn, 503)
    with TestClient(_app(deps)) as client:
        catalog = client.get("/api/phone/chat/models").json()
        response = client.post("/api/phone/chat", json=_payload("warm-catalog-blocked"))
    assert [row["id"] for row in catalog["models"]] == [LOCAL_MODEL_ID]
    assert response.status_code == 503
    assert calls == []
    with deps.connect_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM token_ledger").fetchone()[0] == 0

def test_local_and_sse_never_fetch_catalog(tmp_path, monkeypatch) -> None:
    from app.api.routers import phone_chat
    fetches = [0]
    async def counting_catalog():
        fetches[0] += 1
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0}]
    async def local_route(*_args, **_kwargs):
        return "Локально", {"usage": {}}, "local", LOCAL_MODEL_ID, LOCAL_MODEL_ID, 0.0, "free"
    monkeypatch.setattr(phone_chat, "route_phone_chat", local_route)
    deps = _deps(tmp_path, counting_catalog, default_model=LOCAL_MODEL_ID)
    with TestClient(_app(deps)) as client:
        local_response = client.post("/api/phone/chat", json=_payload("request-local-1", LOCAL_MODEL_ID))
        sse_response = client.post("/api/phone/chat/stream", json=_payload("request-sse-1"))
    assert local_response.status_code == 200
    assert sse_response.status_code == 400
    assert "локальной" in sse_response.json()["detail"].lower()
    assert fetches[0] == 0


# --- transient outage recovery: bounded cooldown, single free probe ---


class _Clock:
    """Deterministic wall clock aligned with persisted failure timestamps."""

    def __init__(self) -> None:
        self.value = datetime.now(timezone.utc).timestamp()

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def _key_status_ok() -> dict:
    return {"configured": True, "ok": True, "status_code": 200,
            "credits": {"ok": True, "status_code": 200, "calculated_balance": 9.0}}


def _service_error_at(tmp_path, *, age_seconds: float, code: int = 503) -> None:
    """Persist a service_error that failed ``age_seconds`` ago."""
    failed_at = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    with sqlite3.connect(tmp_path / "catalog.sqlite3") as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS admin_settings (key TEXT PRIMARY KEY, value_json TEXT, updated_at TEXT)")
        conn.commit()
    with _connect(tmp_path / "catalog.sqlite3")() as conn:
        openrouter_availability.record_failure(conn, code, now=failed_at.isoformat())


def _service_error_recent(tmp_path) -> None:
    """A transient failure inside the recovery cooldown."""
    _service_error_at(tmp_path, age_seconds=5.0)


def _service_error_past_cooldown(tmp_path) -> None:
    """A transient failure older than the recovery cooldown."""
    _service_error_at(tmp_path, age_seconds=openrouter_availability.RECOVERY_COOLDOWN_SECONDS + 5)


def _usable(deps, *, clock):
    return openrouter_availability.usable_text_prices(
        deps.openrouter_text_models, deps.connect_db,
        fetch_key_status=deps.openrouter_key_status, fetch_fresh_catalog=deps.openrouter_text_models, clock=clock)


def test_warm_catalog_known_outage_denies_without_probe_in_cooldown(tmp_path) -> None:
    clock = _Clock()
    probes: list[str] = []

    async def catalog():
        probes.append("catalog")
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0}]

    async def key_status():
        probes.append("key")
        return _key_status_ok()

    deps = _deps(tmp_path, catalog)
    object.__setattr__(deps, "openrouter_key_status", key_status)
    _service_error_recent(tmp_path)
    # Known outage: deny immediately, no probe while the cooldown runs.
    assert asyncio.run(_usable(deps, clock=clock)) == {}
    assert probes == []


def test_after_cooldown_failed_probe_stays_denied(tmp_path) -> None:
    clock = _Clock()
    probes: list[str] = []

    async def broken_catalog():
        probes.append("catalog")
        raise ConnectionError("provider still down")

    async def key_status():
        probes.append("key")
        return _key_status_ok()

    deps = _deps(tmp_path, broken_catalog)
    object.__setattr__(deps, "openrouter_key_status", key_status)
    _service_error_past_cooldown(tmp_path)
    assert asyncio.run(_usable(deps, clock=clock)) == {}
    assert probes == ["key", "catalog"]  # exactly one coalesced free probe
    with deps.connect_db() as conn:
        assert openrouter_availability.load_snapshot(conn)["state"] == "service_error"
    # Failed probe extends the denial: the next call is inside the fresh
    # cooldown and suppresses probes entirely.
    probes.clear()
    clock.advance(openrouter_availability.RECOVERY_COOLDOWN_SECONDS - 1)
    assert asyncio.run(_usable(deps, clock=clock)) == {}
    assert probes == []


def test_after_cooldown_successful_probe_restores_list_and_mocked_send(tmp_path, monkeypatch) -> None:
    from app.api.routers import phone_chat
    clock = _Clock()
    probes: list[str] = []

    async def recovered_catalog():
        probes.append("catalog")
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0, "contextLength": 128000}]

    async def key_status():
        probes.append("key")
        return _key_status_ok()

    deps = _deps(tmp_path, recovered_catalog)
    object.__setattr__(deps, "openrouter_key_status", key_status)
    object.__setattr__(deps, "openrouter_recovery_catalog", recovered_catalog)
    _service_error_past_cooldown(tmp_path)
    monkeypatch.setattr(phone_chat, "route_phone_chat", _counting_route([]))
    with TestClient(_app(deps)) as client:
        # First decision after cooldown: one probe restores the list.
        body = client.get("/api/phone/chat/models").json()
        assert [item["id"] for item in body["models"]] == [LOCAL_MODEL_ID, PAID_MODEL_ID]
        # Second decision: state is available, catalog serves normally.
        response = client.post("/api/phone/chat", json=_payload("request-recovered-1"))
    assert response.status_code == 200, response.text
    assert probes == ["key", "catalog", "catalog"]  # one probe, then normal use
    with deps.connect_db() as conn:
        assert openrouter_availability.load_snapshot(conn)["state"] in {"metadata_ready", "available"}
        assert conn.execute("SELECT COUNT(*) FROM token_ledger").fetchone()[0] >= 1


def test_auth_and_billing_key_failures_never_reinterpret_metadata(tmp_path) -> None:
    clock = _Clock()

    async def catalog():
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0}]

    async def rejected_key():
        return {"configured": True, "ok": False, "status_code": 401,
                "error_code": "KEY_ACCESS_REJECTED"}

    deps = _deps(tmp_path, catalog)
    object.__setattr__(deps, "openrouter_key_status", rejected_key)
    _service_error_past_cooldown(tmp_path)
    # An okay metadata response is not paid entitlement: a rejected key
    # keeps the denial and re-probes on every later attempt.
    assert asyncio.run(_usable(deps, clock=clock)) == {}
    assert asyncio.run(_usable(deps, clock=clock)) == {}

    async def billing_rejected_key():
        return {"configured": True, "ok": True, "status_code": 200,
                "credits": {"ok": False, "status_code": 402}}

    with deps.connect_db() as conn:
        conn.execute("DELETE FROM admin_settings WHERE key = ?", (openrouter_availability.SETTINGS_KEY,))
    _service_error_past_cooldown(tmp_path)
    object.__setattr__(deps, "openrouter_key_status", billing_rejected_key)
    assert asyncio.run(_usable(deps, clock=clock)) == {}


def test_concurrent_picker_and_send_do_not_overwrite_newer_block(tmp_path, monkeypatch) -> None:
    import httpx
    from app.api.routers import phone_chat

    async def verify():
        entered, finish = asyncio.Event(), asyncio.Event()
        calls, paid = [], []

        async def warm_catalog():
            calls.append("warm")
            raise AssertionError("cached rows must not be used by transient recovery")

        async def fresh_catalog():
            calls.append("fresh")
            return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0}]

        async def key_status():
            calls.append("key")
            entered.set()
            await finish.wait()
            return _key_status_ok()

        deps = _deps(tmp_path, warm_catalog)
        object.__setattr__(deps, "openrouter_key_status", key_status)
        object.__setattr__(deps, "openrouter_recovery_catalog", fresh_catalog)
        _service_error_past_cooldown(tmp_path)
        monkeypatch.setattr(phone_chat, "route_phone_chat", _counting_route(paid))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(deps)), base_url="http://testserver") as client:
            owner = asyncio.create_task(client.post("/api/phone/chat", json=_payload("concurrent-owner")))
            await asyncio.wait_for(entered.wait(), 2)
            try:
                picker = await client.get("/api/phone/chat/models")
                follower = await client.post("/api/phone/chat", json=_payload("concurrent-follower"))
                assert [row["id"] for row in picker.json()["models"]] == [LOCAL_MODEL_ID]
                assert follower.status_code == 503
                with deps.connect_db() as conn:
                    openrouter_availability.record_failure(conn, 402)
            finally:
                finish.set()
            response = await owner
        assert response.status_code == 503
        assert calls == ["key", "fresh"] and not paid
        with deps.connect_db() as conn:
            assert openrouter_availability.load_snapshot(conn)["state"] == "billing_blocked"
            assert conn.execute("SELECT COUNT(*) FROM token_ledger").fetchone()[0] == 0

    asyncio.run(verify())


def test_request_scoped_openrouter_failure_does_not_hide_healthy_chat(tmp_path, monkeypatch) -> None:
    from app.api.routers import phone_chat

    async def catalog():
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0}]

    deps = _deps(tmp_path, catalog)
    # Simulate the shared recorder called from the image endpoint for invalid dimensions.
    _service_error_recent(tmp_path)
    with deps.connect_db() as conn:
        openrouter_availability.record_success(conn)
    runtime = openrouter_availability.Runtime(deps.connect_db, lambda: None)
    for code in (400, 404, 405, 415, 422):
        runtime.record(code)
        assert runtime.snapshot()["state"] == "available"
    # Old versions persisted request 400 as service_error. It must not gate a rollout.
    with deps.connect_db() as conn:
        conn.execute("UPDATE admin_settings SET value_json=? WHERE key=?", (
            '{"state":"service_error","lastStatusCode":400}', openrouter_availability.SETTINGS_KEY,
        ))
    monkeypatch.setattr(phone_chat, "route_phone_chat", _counting_route([]))
    with TestClient(_app(deps)) as client:
        assert PAID_MODEL_ID in [row["id"] for row in client.get("/api/phone/chat/models").json()["models"]]
        sent = client.post("/api/phone/chat", json=_payload("request-after-image-400"))
        assert sent.status_code == 200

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
