from __future__ import annotations

import sqlite3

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

def test_get_wrong_tariff_row_absent(tmp_path) -> None:
    async def catalog():
        return [{"id": PAID_MODEL_ID, "inputPerMillionUsd": 1.0, "outputPerMillionUsd": 2.0, "contextLength": 128000}]
    with TestClient(_app(_deps(tmp_path, catalog, tier="pro"))) as client:
        body = client.get("/api/phone/chat/models").json()
    assert next((item for item in body["models"] if item["id"] == PAID_MODEL_ID), None) is None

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
    deps = _deps(tmp_path, counting_catalog, tier="pro", default_model=LOCAL_MODEL_ID)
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
