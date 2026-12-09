"""E2E coverage for the opt-in local llama.cpp chat slice (LOCAL-QWEN-CHAT-001).

Every test drives the real phone-chat router, lifecycle, persistence and the
real llama.cpp adapter against a deterministic loopback fixture server. No
test reaches a real model server, credentials or a paid provider: the
OpenRouter callables are counted stubs and must stay untouched on this route.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.routers.phone_chat import PhoneChatDependencies, create_phone_chat_router
from app.database import PHONE_CHAT_HISTORY_SCHEMA_SQL, PHONE_CHAT_REQUEST_LIFECYCLE_SCHEMA_SQL
from app.services import chat_request_lifecycle

MODEL_ID = "qwen3-35b-xl"
LLAMA_MODEL_ID = f"llama:{MODEL_ID}"
REPLY_TEXT = "Привет! Я локальный Qwen 35B XL."
REPLY_PIECES = ("Привет! ", "Я локальный ", "Qwen 35B XL.")


class _FixtureState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.models_calls = 0
        self.chat_calls = 0
        self.mode = "ok"  # ok | partial | error
        self.last_body: dict[str, Any] | None = None


class _FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args: Any) -> None:  # keep test output clean
        pass

    def do_GET(self) -> None:
        if self.path != "/v1/models":
            self.send_error(404)
            return
        with self.server.state.lock:  # type: ignore[attr-defined]
            self.server.state.models_calls += 1  # type: ignore[attr-defined]
        payload = json.dumps({"object": "list", "data": [{"id": MODEL_ID, "owned_by": "local"}]}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        with self.server.state.lock:  # type: ignore[attr-defined]
            self.server.state.chat_calls += 1  # type: ignore[attr-defined]
            self.server.state.last_body = body  # type: ignore[attr-defined]
            mode = self.server.state.mode  # type: ignore[attr-defined]
        if mode == "error":
            self.send_response(500)
            self.send_header("content-length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        pieces = REPLY_PIECES[:1] if mode == "partial" else REPLY_PIECES
        for piece in pieces:
            chunk = json.dumps({"choices": [{"delta": {"content": piece}}]}, ensure_ascii=False)
            self.wfile.write(f"data: {chunk}\n\n".encode())
        if mode != "partial":
            self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


@pytest.fixture
def fixture_server():
    state = _FixtureState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
    server.state = state  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _configure(monkeypatch, base_url: str, *, enabled: bool) -> None:
    monkeypatch.setenv("LLAMA_CPP_BASE_URL", base_url)
    monkeypatch.setenv("LLAMA_CPP_CHAT_ENABLED", "1" if enabled else "0")


def _database(path) -> None:
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE users (
              id TEXT PRIMARY KEY,
              internal_user_id TEXT,
              plan TEXT NOT NULL DEFAULT 'mini',
              role TEXT NOT NULL DEFAULT 'user',
              token_balance INTEGER NOT NULL,
              daily_tokens_used INTEGER NOT NULL DEFAULT 0,
              last_daily_reset TEXT,
              tokens_used INTEGER NOT NULL DEFAULT 0,
              last_seen_at TEXT
            );
            CREATE TABLE token_ledger (
              id TEXT PRIMARY KEY,
              user_id TEXT NOT NULL,
              delta INTEGER NOT NULL,
              reason TEXT NOT NULL,
              meta_json TEXT,
              created_at TEXT NOT NULL
            );
            """
        )
        conn.execute("INSERT INTO users (id,token_balance) VALUES ('user-1',100)")
        conn.executescript(PHONE_CHAT_REQUEST_LIFECYCLE_SCHEMA_SQL)
        conn.executescript(PHONE_CHAT_HISTORY_SCHEMA_SQL)


def _connect(path):
    def connect() -> sqlite3.Connection:
        conn = sqlite3.connect(path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    return connect


def _deps(
    path, *, trusted: bool = True, openrouter_calls: list[int] | None = None,
    chat_flags: dict[str, bool] | None = None,
) -> PhoneChatDependencies:
    def require_user(_request):
        if not trusted:
            raise HTTPException(401, "Требуется вход в аккаунт.")
        return {"legacy_user_id": "user-1", "internal_user_id": "internal-1", "session_id": "session-1"}

    async def openrouter_text_models():
        if openrouter_calls is not None:
            openrouter_calls.append(1)
        return []

    return PhoneChatDependencies(
        require_trusted_user=require_user,
        assistant_models_config=lambda: {"chat": {
            "enabled": True,
            "localEnabled": True,
            "localModel": "gemma4:12b",
            "defaultModel": "local:izo-chat",
            "publishedApiModels": [],
            "enabledApiModels": [],
            "apiTokenCosts": {},
            "apiTierAccess": {},
            "usageBillingEnabled": False,
            **(chat_flags or {}),
        }},
        openrouter_headers=lambda: {},
        record_openrouter_availability=lambda _status: None,
        record_event=lambda *_args, **_kwargs: None,
        openrouter_text_models=openrouter_text_models,
        request_lifecycle=chat_request_lifecycle.ChatRequestLifecycle(
            connect=_connect(path),
            get_tariffs=lambda _conn: {"mini": {"daily_tokens": 25}},
            reconcile_tariff=lambda *_args, **_kwargs: None,
        ),
        connect_db=_connect(path),
        usd_rub_snapshot=lambda: {},
        openrouter_economy=lambda: {},
    )


def _app(deps: PhoneChatDependencies) -> FastAPI:
    app = FastAPI()
    app.include_router(create_phone_chat_router(deps))
    return app


def _chat_payload(*, request_id: str, thread_id: str, model_id: str = LLAMA_MODEL_ID) -> dict[str, Any]:
    return {
        "messages": [{"role": "user", "content": "Привет, Qwen?"}],
        "modelId": model_id,
        "requestId": request_id,
        "toolChoice": "auto",
        "threadId": thread_id,
    }


def _create_thread(client: TestClient) -> str:
    response = client.post("/api/phone/chat/threads", json={"title": "Qwen локально", "chatModelId": LLAMA_MODEL_ID})
    assert response.status_code == 200
    return str(response.json()["thread"]["id"])


def test_catalog_publishes_local_qwen_entry_when_enabled(tmp_path, monkeypatch, fixture_server) -> None:
    state, base_url = fixture_server
    _configure(monkeypatch, base_url, enabled=True)
    path = tmp_path / "catalog.sqlite3"
    _database(path)

    with TestClient(_app(_deps(path))) as client:
        response = client.get("/api/phone/chat/models")

    assert response.status_code == 200
    entry = next(item for item in response.json()["models"] if item["id"] == LLAMA_MODEL_ID)
    assert entry["provider"] == "local"
    assert entry["tokenCost"] == 0
    assert entry["tokenKind"] == "free"
    assert entry["available"] is True
    assert state.models_calls == 1


def test_catalog_omits_local_qwen_when_transport_disabled(tmp_path, monkeypatch, fixture_server) -> None:
    state, base_url = fixture_server
    _configure(monkeypatch, base_url, enabled=False)
    path = tmp_path / "catalog-off.sqlite3"
    _database(path)

    with TestClient(_app(_deps(path))) as client:
        response = client.get("/api/phone/chat/models")

    assert response.status_code == 200
    assert not [item for item in response.json()["models"] if str(item["id"]).startswith("llama:")]
    assert state.models_calls == 0


@pytest.mark.parametrize("flag", ["enabled", "localEnabled"])
def test_admin_disable_hides_and_blocks_qwen_without_provider_calls(tmp_path, monkeypatch, fixture_server, flag) -> None:
    state, base_url = fixture_server
    _configure(monkeypatch, base_url, enabled=True)
    path = tmp_path / "admin-disable.sqlite3"
    _database(path)

    with TestClient(_app(_deps(path, chat_flags={flag: False}))) as client:
        catalog = client.get("/api/phone/chat/models")
        assert catalog.status_code == 200
        assert not any(item["id"].startswith("llama:") for item in catalog.json()["models"])
        payload = _chat_payload(request_id="request-admin-disable", thread_id="")
        payload.pop("threadId")
        assert client.post("/api/phone/chat", json=payload).status_code == 400

    assert (state.models_calls, state.chat_calls) == (0, 0)


def test_signed_in_user_gets_visible_reply_and_it_persists_after_reload(tmp_path, monkeypatch, fixture_server) -> None:
    state, base_url = fixture_server
    _configure(monkeypatch, base_url, enabled=True)
    path = tmp_path / "e2e.sqlite3"
    _database(path)
    openrouter_calls: list[int] = []

    with TestClient(_app(_deps(path, openrouter_calls=openrouter_calls))) as client:
        thread_id = _create_thread(client)
        answer = client.post("/api/phone/chat", json=_chat_payload(request_id="request-qwen-1", thread_id=thread_id))
        assert answer.status_code == 200
        body = answer.json()
        assert body["reply"] == REPLY_TEXT
        assert body["modelId"] == LLAMA_MODEL_ID
        assert body["provider"] == "llama-cpp"
        assert body["chargedTokens"] == 0
        assert body["tokenKind"] == "free"
        assert body["messageId"]

        # "Reload": a brand-new read of persisted history must show the same text.
        persisted = client.get(f"/api/phone/chat/threads/{thread_id}/messages")

    assert persisted.status_code == 200
    messages = persisted.json()["messages"]
    assistant = [item for item in messages if item["role"] == "assistant"]
    assert [item["content"] for item in messages] == ["Привет, Qwen?", REPLY_TEXT]
    assert assistant[0]["model"] == LLAMA_MODEL_ID
    assert assistant[0]["provider"] == "llama-cpp"
    assert assistant[0]["chargedTokens"] == 0
    assert assistant[0]["tokenKind"] == "free"

    # Exactly one catalog probe and one generation call; no paid provider touched.
    assert state.models_calls == 1
    assert state.chat_calls == 1
    assert openrouter_calls == []
    assert state.last_body is not None
    assert state.last_body["model"] == MODEL_ID
    assert state.last_body["stream"] is True
    assert state.last_body["messages"][0]["role"] == "system"


def test_unauthorized_chat_makes_no_local_or_paid_calls(tmp_path, monkeypatch, fixture_server) -> None:
    state, base_url = fixture_server
    _configure(monkeypatch, base_url, enabled=True)
    path = tmp_path / "auth.sqlite3"
    _database(path)
    openrouter_calls: list[int] = []

    with TestClient(_app(_deps(path, trusted=False, openrouter_calls=openrouter_calls))) as client:
        response = client.post(
            "/api/phone/chat",
            json=_chat_payload(request_id="request-qwen-auth", thread_id="ab" * 16),
        )

    assert response.status_code == 401
    assert state.models_calls == 0
    assert state.chat_calls == 0
    assert openrouter_calls == []


def test_unlisted_model_is_rejected_without_chat_call_or_completed_record(tmp_path, monkeypatch, fixture_server) -> None:
    state, base_url = fixture_server
    _configure(monkeypatch, base_url, enabled=True)
    path = tmp_path / "unlisted.sqlite3"
    _database(path)
    openrouter_calls: list[int] = []

    with TestClient(_app(_deps(path, openrouter_calls=openrouter_calls))) as client:
        thread_id = _create_thread(client)
        response = client.post(
            "/api/phone/chat",
            json=_chat_payload(request_id="request-qwen-unlisted", thread_id=thread_id, model_id="llama:not-listed"),
        )
        persisted = client.get(f"/api/phone/chat/threads/{thread_id}/messages")

    assert response.status_code == 400
    assert state.chat_calls == 0
    assert openrouter_calls == []
    assert persisted.json()["messages"] == []
    with _connect(path)() as conn:
        assert conn.execute("SELECT COUNT(*) FROM phone_chat_requests").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM phone_chat_messages").fetchone()[0] == 0


def test_disabled_transport_rejects_model_without_any_call(tmp_path, monkeypatch, fixture_server) -> None:
    state, base_url = fixture_server
    _configure(monkeypatch, base_url, enabled=False)
    path = tmp_path / "disabled.sqlite3"
    _database(path)

    with TestClient(_app(_deps(path))) as client:
        thread_id = _create_thread(client)
        response = client.post("/api/phone/chat", json=_chat_payload(request_id="request-qwen-disabled", thread_id=thread_id))

    assert response.status_code == 400
    assert state.models_calls == 0
    assert state.chat_calls == 0
    with _connect(path)() as conn:
        assert conn.execute("SELECT COUNT(*) FROM phone_chat_requests").fetchone()[0] == 0


@pytest.mark.parametrize("mode", ["partial", "error"])
def test_failed_upstream_stream_returns_502_without_completed_record(tmp_path, monkeypatch, fixture_server, mode) -> None:
    state, base_url = fixture_server
    _configure(monkeypatch, base_url, enabled=True)
    state.mode = mode
    path = tmp_path / f"failed-{mode}.sqlite3"
    _database(path)

    with TestClient(_app(_deps(path))) as client:
        thread_id = _create_thread(client)
        answer = client.post("/api/phone/chat", json=_chat_payload(request_id=f"request-qwen-{mode}", thread_id=thread_id))
        persisted = client.get(f"/api/phone/chat/threads/{thread_id}/messages")

    assert answer.status_code == 502
    assert state.chat_calls == 1
    # The exchange is persisted atomically on success only: no false record.
    assert persisted.json()["messages"] == []
    with _connect(path)() as conn:
        row = conn.execute("SELECT state FROM phone_chat_requests").fetchone()
        assert row["state"] == "failed"
        assert conn.execute("SELECT COUNT(*) FROM phone_chat_messages").fetchone()[0] == 0
        # Zero-cost route: balance stays untouched and the ledger only holds a
        # zero-delta claim (nothing was ever charged or refunded in tokens).
        assert conn.execute("SELECT token_balance FROM users WHERE id='user-1'").fetchone()[0] == 100
        assert conn.execute("SELECT COALESCE(SUM(delta),0) FROM token_ledger").fetchone()[0] == 0