"""Actual POST /api/phone/chat through real lifecycle/SQLite with fake Polza provider.

The review demanded real authenticated router dispatch, not just helper tests:
same request ID twice, one vendor send, one ledger, two history rows, exact
RUB settlement, no OpenRouter fallback, no admin bypass.
"""
from __future__ import annotations

import httpx
import json
import sqlite3
import threading
from contextlib import closing
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routers.phone_chat import PhoneChatDependencies, create_phone_chat_router
from app.database import PHONE_CHAT_HISTORY_SCHEMA_SQL, PHONE_CHAT_REQUEST_LIFECYCLE_SCHEMA_SQL
from app.services import chat_request_lifecycle, polza_catalog, polza_text_route


@pytest.fixture(autouse=True)
def _configured_fixture_socket(monkeypatch, tmp_path):
    # The strict private client still requires a configured absolute path even
    # when the test supplies an in-memory transport. Nothing binds or dials it.
    from app.integrations import polza
    monkeypatch.setattr(polza.socket, "AF_UNIX", 1, raising=False)
    monkeypatch.setenv(polza.POLZA_PRIVATE_SOCK_ENV, str(tmp_path / "fixture-only.sock"))
    monkeypatch.setenv("POLZA_CHAT_RELAY_MODELS", "openai/gpt-4o")


POLZA_MODEL_ID = "polza:openai/gpt-4o"
REPLY_TEXT = "Привет! Я GPT-4o через Polza."
CATALOG_ROW = {
    "id": POLZA_MODEL_ID, "upstreamId": "openai/gpt-4o", "name": "GPT-4o",
    "provider": "polza", "supplier": "openai", "modelType": "chat", "group": "text",
    "inputModalities": ["text"], "outputModalities": ["text"], "contextLength": 128000,
    "inputPerMillionRub": "7.50", "outputPerMillionRub": "22.50", "currency": "RUB",
    "pricingVerified": True, "pricingConditional": False, "quotedUnits": None,
}


class _FakePolzaState:
    """Thread-safe counter and payload for the fixture provider."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.wallet_available = "20"
        self.send_count = 0
        self.last_body: dict[str, Any] | None = None
        self.payload: dict[str, Any] | None = None


class _FakePolzaTransport(httpx.AsyncBaseTransport):
    """Minimal httpx transport seam that returns a canned Polza response."""

    def __init__(self, state: _FakePolzaState) -> None:
        self.state = state

    async def handle_async_request(self, request):
        with self.state.lock:
            self.state.send_count += 1
            self.state.last_body = json.loads(request.content or b"{}")
        return httpx.Response(
            200,
            json=self.state.payload or {
                "id": "gen_fixture_123",
                "choices": [{"message": {"role": "assistant", "content": REPLY_TEXT}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50, "cost_rub": "0.001"},
            },
        )


def _database(path) -> None:
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE users (
              id TEXT PRIMARY KEY, internal_user_id TEXT,
              plan TEXT NOT NULL DEFAULT 'mini', role TEXT NOT NULL DEFAULT 'user',
              token_balance INTEGER NOT NULL, daily_tokens_used INTEGER NOT NULL DEFAULT 0,
              last_daily_reset TEXT, tokens_used INTEGER NOT NULL DEFAULT 0, last_seen_at TEXT
            );
            CREATE TABLE token_ledger (
              id TEXT PRIMARY KEY, user_id TEXT NOT NULL, delta INTEGER NOT NULL,
              reason TEXT NOT NULL, meta_json TEXT, created_at TEXT NOT NULL
            );
            CREATE TABLE admin_settings (
              key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            """
        )
        conn.execute("INSERT INTO users (id,token_balance) VALUES ('user-1',100)")
        conn.execute("INSERT INTO users (id,plan,role,token_balance) VALUES ('admin-user','admin','admin',100)")
        conn.executescript(PHONE_CHAT_REQUEST_LIFECYCLE_SCHEMA_SQL)
        conn.executescript(PHONE_CHAT_HISTORY_SCHEMA_SQL)
        # Apply the v9 migration that adds provider_cost_rub to phone_chat_messages.
        conn.executescript("ALTER TABLE phone_chat_messages ADD COLUMN provider_cost_rub TEXT;")


def _connect(path):
    def connect() -> sqlite3.Connection:
        conn = sqlite3.connect(path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn
    return connect


def _seed_polza_setup(path) -> None:
    """Seed catalog, retail entry and thread."""
    connect = _connect(path)
    with closing(connect()) as db, db:
        state = {"revision": 1, "fetchedAt": "2026-12-10T12:00:00+00:00", "lastError": None, "rows": [CATALOG_ROW]}
        db.execute(
            "INSERT INTO admin_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            (polza_catalog.CATALOG_SETTINGS_KEY, json.dumps(state), "2026-12-10T12:00:00+00:00"),
        )
        entry = {
            "enabled": True, "plans": ["mini"],
            "retailInRub": "7.50", "retailOutRub": "22.50", "creditRub": "0.20",
            "maxInputTokens": 1000, "maxOutputTokens": 500, "maxReserveMilli": 10000,
        }
        db.execute(
            "INSERT INTO admin_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            (polza_text_route.POLZA_RETAIL_SETTINGS_KEY, json.dumps({POLZA_MODEL_ID: entry}), "2026-12-10T12:00:00+00:00"),
        )
        db.execute(
            "INSERT INTO phone_chat_threads (id,user_id,title,chat_model_id,context_chars,created_at,updated_at) "
            "VALUES (?,?,?,?,60000,?,?)",
            ("abcdef12", "user-1", "Polza test", POLZA_MODEL_ID, "2026-12-10T12:00:00+00:00", "2026-12-10T12:00:00+00:00"),
        )


async def _empty_catalog():
    return []


def _deps(path, *, fake_state: _FakePolzaState) -> PhoneChatDependencies:
    connect = _connect(path)

    async def probe(_key):
        return {"verified": True, "keyUsageRub": {"limit_remaining": None},
                "balanceRub": {"amount": "20", "available": fake_state.wallet_available}}

    return PhoneChatDependencies(
        require_trusted_user=lambda _request: {"legacy_user_id": "user-1", "internal_user_id": "i-1", "session_id": "s-1"},
        assistant_models_config=lambda: {"chat": {
            "enabled": True, "localEnabled": True, "localModel": "gemma",
            "defaultModel": "local:izo-chat", "systemPrompt": "Fixture.", "publishedApiModels": [], "enabledApiModels": [],
            "apiTokenCosts": {}, "apiTierAccess": {},
        }},
        openrouter_headers=lambda: {},
        record_openrouter_availability=lambda _status: None,
        record_event=lambda *_args, **_kwargs: None,
        openrouter_text_models=_empty_catalog,
        request_lifecycle=chat_request_lifecycle.ChatRequestLifecycle(
            connect=connect, get_tariffs=lambda _conn: {"mini": {"daily_tokens": 25}},
            reconcile_tariff=lambda *_args, **_kwargs: None,
        ),
        connect_db=connect,
        usd_rub_snapshot=lambda: {"rate": 80},
        openrouter_economy=lambda: {"tokenRub": 5},
        polza_api_key=lambda: "pza_" + "fixture-not-a-credential",
        polza_transport=lambda: _FakePolzaTransport(fake_state),
        polza_health_probe=probe,
    )


def _app(deps: PhoneChatDependencies) -> FastAPI:
    app = FastAPI()
    app.include_router(create_phone_chat_router(deps))
    return app


def _payload(request_id: str, *, thread_id: str | None = None) -> dict:
    body = {
        "messages": [{"role": "user", "content": "Привет!"}],
        "modelId": POLZA_MODEL_ID,
        "requestId": request_id,
    }
    if thread_id:
        body["threadId"] = thread_id
    return body


def test_real_post_dispatches_polza_with_one_send_one_ledger_two_history_rows(tmp_path) -> None:
    """Real authenticated POST through lifecycle/SQLite with fake provider."""
    path = tmp_path / "polza_e2e.sqlite3"
    _database(path)
    _seed_polza_setup(path)
    fake_state = _FakePolzaState()
    app = _app(_deps(path, fake_state=fake_state))
    payload = _payload("request-e2e-1", thread_id="abcdef12")

    with TestClient(app) as client:
        models = client.get("/api/phone/chat/models").json()["models"]
        row, = [x for x in models if x["provider"] == "polza"]
        assert row["id"] == POLZA_MODEL_ID and row["contextChars"] == 242
        assert row["inputPerMillionProductTokens"] == 37.5 and row["outputPerMillionProductTokens"] == 112.5
        assert row["retailPerMillionProductTokens"] == 112.5 and "Бюджет" in row["priceGuidance"]
        first = client.post("/api/phone/chat", json=payload)
        second = client.post("/api/phone/chat", json=payload)  # Replay.

    assert first.status_code == 200, first.text
    assert second.status_code == 200
    assert second.json() == first.json()  # Exact replay.
    assert fake_state.send_count == 1  # One vendor send across replay.
    body = first.json()
    assert body["provider"] == "polza"
    assert body["modelId"] == POLZA_MODEL_ID
    assert body["reply"] == REPLY_TEXT
    assert body["chargedTokens"] == 0.010
    assert body["reservedTokens"] == 0.094
    assert body["costUsd"] is None
    assert "providerCostRub" not in body and "cost_rub" not in body["usage"]
    assert body["messageId"]  # History persisted.

    with _connect(path)() as conn:
        assert conn.execute("SELECT COUNT(*) FROM token_ledger WHERE reason='chat'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM token_ledger WHERE reason='chat_settlement'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM phone_chat_messages").fetchone()[0] == 2
        assert conn.execute("SELECT state FROM phone_chat_requests").fetchone()[0] == "succeeded"
        charge_json = conn.execute("SELECT charge_json FROM phone_chat_requests").fetchone()[0]
        charge = json.loads(charge_json)
        assert "polzaDispatchV1" in charge  # Fence marker.
        assert "polzaReceiptV1" in charge  # Private receipt.
        assert charge["polzaReceiptV1"]["status"] == "actual"
        assert charge["polzaReceiptV1"]["actualCostRub"] == "0.001"


def test_polza_denied_plan_never_reaches_openrouter(tmp_path) -> None:
    """Denied Polza selector (plan not granted) fails closed, never falls back."""
    path = tmp_path / "polza_denied.sqlite3"
    _database(path)
    _seed_polza_setup(path)
    fake_state = _FakePolzaState()
    # Overwrite retail to deny mini.
    connect = _connect(path)
    with closing(connect()) as db, db:
        entry = {
            "enabled": True, "plans": ["admin"],  # Mini not granted.
            "retailInRub": "7.50", "retailOutRub": "22.50", "creditRub": "0.20",
            "maxInputTokens": 1000, "maxOutputTokens": 500, "maxReserveMilli": 10000,
        }
        db.execute(
            "UPDATE admin_settings SET value_json=? WHERE key=?",
            (json.dumps({POLZA_MODEL_ID: entry}), polza_text_route.POLZA_RETAIL_SETTINGS_KEY),
        )
    deps = _deps(path, fake_state=fake_state)
    # Count OpenRouter calls.
    openrouter_calls = [0]
    original_catalog = deps.openrouter_text_models
    def counting_catalog():
        openrouter_calls[0] += 1
        return original_catalog()
    deps = PhoneChatDependencies(
        **{**deps.__dict__, "openrouter_text_models": counting_catalog},
    )
    app = _app(deps)

    with TestClient(app) as client:
        response = client.post("/api/phone/chat", json=_payload("request-denied-1"))

    assert response.status_code == 400
    assert "недоступна" in response.json()["detail"]
    assert fake_state.send_count == 0  # No Polza send.
    assert openrouter_calls[0] == 0  # No OpenRouter call.


def test_healthy_polza_for_another_public_plan_is_locked_without_admission(tmp_path) -> None:
    path = tmp_path / "polza_tariff_locked.sqlite3"
    _database(path)
    _seed_polza_setup(path)
    fake = _FakePolzaState()
    with _connect(path)() as conn:
        raw = conn.execute("SELECT value_json FROM admin_settings WHERE key=?", (polza_text_route.POLZA_RETAIL_SETTINGS_KEY,)).fetchone()[0]
        rules = json.loads(raw)
        rules[POLZA_MODEL_ID]["plans"] = ["pro", "admin"]
        conn.execute("UPDATE admin_settings SET value_json=? WHERE key=?", (json.dumps(rules), polza_text_route.POLZA_RETAIL_SETTINGS_KEY))
    with TestClient(_app(_deps(path, fake_state=fake))) as client:
        listing = client.get("/api/phone/chat/models").json()
        paid = next(row for row in listing["models"] if row["id"] == POLZA_MODEL_ID)
        assert paid["available"] is False and paid["requiredPlans"] == ["pro"]
        assert listing["defaultModel"] != POLZA_MODEL_ID
        assert client.post("/api/phone/chat", json=_payload("healthy-locked-1")).status_code == 400
    assert fake.send_count == 0


def test_polza_no_admin_bypass_admin_not_in_plans_denied(tmp_path) -> None:
    """Admin plan without explicit grant in the retail entry is denied."""
    path = tmp_path / "polza_admin_denied.sqlite3"
    _database(path)
    _seed_polza_setup(path)
    fake_state = _FakePolzaState()
    # Admin not in plans.
    connect = _connect(path)
    with closing(connect()) as db, db:
        entry = {
            "enabled": True, "plans": ["mini"],  # Admin not granted.
            "retailInRub": "7.50", "retailOutRub": "22.50", "creditRub": "0.20",
            "maxInputTokens": 1000, "maxOutputTokens": 500, "maxReserveMilli": 10000,
        }
        db.execute(
            "UPDATE admin_settings SET value_json=? WHERE key=?",
            (json.dumps({POLZA_MODEL_ID: entry}), polza_text_route.POLZA_RETAIL_SETTINGS_KEY),
        )
    deps = PhoneChatDependencies(
        require_trusted_user=lambda _request: {"legacy_user_id": "admin-user", "internal_user_id": "i-admin", "session_id": "s-admin"},
        assistant_models_config=lambda: {"chat": {
            "enabled": True, "localEnabled": True, "localModel": "gemma",
            "defaultModel": "local:izo-chat", "publishedApiModels": [], "enabledApiModels": [],
            "apiTokenCosts": {}, "apiTierAccess": {},
        }},
        openrouter_headers=lambda: {},
        record_openrouter_availability=lambda _status: None,
        record_event=lambda *_args, **_kwargs: None,
        openrouter_text_models=_empty_catalog,
        request_lifecycle=chat_request_lifecycle.ChatRequestLifecycle(
            connect=_connect(path), get_tariffs=lambda _conn: {"admin": {"daily_tokens": 100}},
            reconcile_tariff=lambda *_args, **_kwargs: None,
        ),
        connect_db=_connect(path),
        usd_rub_snapshot=lambda: {"rate": 80},
        openrouter_economy=lambda: {"tokenRub": 5},
        polza_api_key=lambda: "pza_" + "fixture-not-a-credential",
        polza_transport=lambda: _FakePolzaTransport(fake_state),
    )
    app = _app(deps)

    with TestClient(app) as client:
        response = client.post("/api/phone/chat", json=_payload("request-admin-denied-1"))

    assert response.status_code == 400
    assert fake_state.send_count == 0  # No send.


def test_invalid_usage_refunds_and_replay_does_not_send(tmp_path):
    path = tmp_path / "invalid_usage.sqlite3"
    _database(path)
    _seed_polza_setup(path)
    fake = _FakePolzaState()
    fake.payload = {"id": "gen_fixture_123", "choices": [{"message": {"content": "reply"}}],
                    "usage": {"prompt_tokens": 999999, "completion_tokens": 1, "cost_rub": "0.001"}}
    payload = _payload("bad-usage-1", thread_id="abcdef12")
    with TestClient(_app(_deps(path, fake_state=fake))) as client:
        assert client.post("/api/phone/chat", json=payload).status_code == 502
        assert client.post("/api/phone/chat", json=payload).status_code == 502
    with _connect(path)() as conn:
        assert fake.send_count == 1
        assert conn.execute("SELECT COUNT(*) FROM phone_chat_messages").fetchone()[0] == 0
        state, raw = conn.execute("SELECT state,charge_json FROM phone_chat_requests").fetchone()
        assert state == "failed" and json.loads(raw)["polzaReceiptV1"]["actualCostRub"] == "0.001"
        assert conn.execute("SELECT accrued_millitokens FROM chat_billing_meters").fetchone()[0] == 0


def test_oversize_input_rejects_before_debit(tmp_path):
    path = tmp_path / "oversize.sqlite3"
    _database(path)
    _seed_polza_setup(path)
    fake = _FakePolzaState()
    payload = _payload("oversize-request-1")
    payload["messages"][0]["content"] = "?" * 1000
    with TestClient(_app(_deps(path, fake_state=fake))) as client:
        assert client.post("/api/phone/chat", json=payload).status_code == 400
    with _connect(path)() as conn:
        assert fake.send_count == 0
        assert conn.execute("SELECT COUNT(*) FROM token_ledger").fetchone()[0] == 0


def test_supplier_price_increase_hides_and_blocks_old_grant(tmp_path):
    path = tmp_path / "supplier-rise.sqlite3"
    _database(path)
    _seed_polza_setup(path)
    fake = _FakePolzaState()
    with _connect(path)() as conn:
        state = polza_catalog.catalog_state(conn)
        state["rows"][0]["inputPerMillionRub"] = "8.00"
        conn.execute("UPDATE admin_settings SET value_json=? WHERE key=?",
                     (json.dumps(state), polza_catalog.CATALOG_SETTINGS_KEY))
    with TestClient(_app(_deps(path, fake_state=fake))) as client:
        assert all(m["id"] != POLZA_MODEL_ID for m in client.get("/api/phone/chat/models").json()["models"])
        assert client.post("/api/phone/chat", json=_payload("supplier-rise-1")).status_code == 400
    assert fake.send_count == 0


def test_long_stored_thread_keeps_latest_complete_exchange_and_user(tmp_path):
    path = tmp_path / "long_history.sqlite3"
    _database(path)
    _seed_polza_setup(path)
    from app.services import phone_chat_history
    with _connect(path)() as conn:
        for question, reply in [("old " * 400, "old reply"), ("recent question", "recent answer")]:
            phone_chat_history.add_exchange(
                conn, "user-1", "abcdef12", user_content=question, assistant_content=reply,
                provider="local", model="local:izo-chat", tools=[], charged_tokens=0, token_kind="free",
            )
    fake = _FakePolzaState()
    payload = _payload("long-history-1", thread_id="abcdef12")
    with TestClient(_app(_deps(path, fake_state=fake))) as client:
        response = client.post("/api/phone/chat", json=payload)
    assert response.status_code == 200 and fake.send_count == 1
    messages = fake.last_body["messages"]
    assert messages[0]["role"] == "system"
    assert [turn["content"] for turn in messages[1:]] == [
        "recent question", "recent answer", payload["messages"][-1]["content"],
    ]


def test_missing_relay_allowlist_hides_and_rejects_chat(tmp_path, monkeypatch):
    path = tmp_path / "unrouted.sqlite3"
    _database(path)
    _seed_polza_setup(path)
    monkeypatch.setenv("POLZA_CHAT_RELAY_MODELS", "openai/gpt-4o,openai/gpt-4o")
    fake = _FakePolzaState()
    with TestClient(_app(_deps(path, fake_state=fake))) as c:
        assert all(m["id"] != POLZA_MODEL_ID for m in c.get("/api/phone/chat/models").json()["models"])
        assert c.post("/api/phone/chat", json=_payload("not-routed-1")).status_code == 400
    assert fake.send_count == 0


def test_long_wire_history_stays_within_relay_limits():
    from app.services.polza_text_route import fit_polza_history
    system = {"role": "system", "content": "system"}
    last = {"role": "user", "content": "latest"}
    pair = [{"role": "user", "content": chr(34) * 950}, {"role": "assistant", "content": chr(92) * 950}]
    fitted = fit_polza_history([system, *(pair * 80), last], 262144)
    assert fitted[0] == system and fitted[-1] == last and len(fitted) <= 64
    assert fitted[1]["role"] == "user" and len(json.dumps(fitted).encode()) <= 60_000


def test_wallet_exhaustion_hides_paid_chat_and_blocks_new_but_preserves_replay(tmp_path) -> None:
    path = tmp_path / "polza_wallet.sqlite3"
    _database(path)
    _seed_polza_setup(path)
    state = _FakePolzaState()
    app = _app(_deps(path, fake_state=state))
    payload = _payload("wallet-original", thread_id="abcdef12")

    with TestClient(app) as client:
        first = client.post("/api/phone/chat", json=payload)
        assert first.status_code == 200 and state.send_count == 1

        # Net spendable balance becomes zero while the wallet total is still 20.
        state.wallet_available = "0"
        app.state.izo_polza_provider_health.invalidate()
        models = client.get("/api/phone/chat/models").json()["models"]
        assert not any(row["provider"] == "polza" for row in models)
        assert any(row["provider"] == "local" for row in models)
        assert client.post("/api/phone/chat", json=_payload("wallet-blocked", thread_id="abcdef12")).status_code == 503
        assert client.post("/api/phone/chat", json=payload).json() == first.json()
        assert state.send_count == 1

        state.wallet_available = "20"
        app.state.izo_polza_provider_health.invalidate()
        models = client.get("/api/phone/chat/models").json()["models"]
        assert [row["id"] for row in models if row["provider"] == "polza"] == [POLZA_MODEL_ID]

    with _connect(path)() as conn:
        assert conn.execute("SELECT COUNT(*) FROM token_ledger WHERE reason='chat'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM phone_chat_requests").fetchone()[0] == 1


def test_slow_initial_health_announces_pending_then_returns_eligible_models(tmp_path):
    import asyncio
    from dataclasses import replace
    path = tmp_path / "polza_slow_health.sqlite"
    _database(path)
    _seed_polza_setup(path)
    provider = _FakePolzaState()
    deps = _deps(path, fake_state=provider)
    release = threading.Event()
    reads = []

    async def probe(_key):
        reads.append(1)
        assert await asyncio.to_thread(release.wait, 6)
        return {"verified": True, "keyUsageRub": {"limit_remaining": None},
                "balanceRub": {"amount": "20", "available": "20"}}

    with TestClient(_app(replace(deps, polza_health_probe=probe))) as client:
        try:
            cold = client.get("/api/phone/chat/models").json()
            assert cold.get("modelsPending") is True
            assert not any(row["provider"] == "polza" for row in cold["models"])
            assert any(row["provider"] == "local" for row in cold["models"])
        finally:
            release.set()
        recovered = client.get("/api/phone/chat/models").json()
        assert "modelsPending" not in recovered
        assert [row["id"] for row in recovered["models"] if row["provider"] == "polza"] == [POLZA_MODEL_ID]
    assert reads == [1] and provider.send_count == 0
