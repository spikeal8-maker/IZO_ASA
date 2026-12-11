"""Chat model-default and catalog-dedup contract (IZO-CHAT-MODEL-DEFAULT-001).

Fake providers only: the catalog shows one row per real model id (the generic
alias row disappears while the llama.cpp runtime lists real models), unnamed
requests resolve to the real default with the bounded admin prompt injected
exactly once, explicit selections and historical aliases keep working without
row rewrites, and fallback never lands silently on a paid model.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.routers import phone_chat as phone_chat_module
from app.api.routers.phone_chat import PhoneChatDependencies, create_phone_chat_router
from app.database import PHONE_CHAT_HISTORY_SCHEMA_SQL, PHONE_CHAT_REQUEST_LIFECYCLE_SCHEMA_SQL
from app.services import chat_model_defaults, chat_request_lifecycle
from app.services.chat_billing import normalize_chat_config

QWEN_MODEL = "Qwen4-35B-XL"
LLAMA_QWEN = f"llama:{QWEN_MODEL}"
SECOND_MODEL = "Ltx-Small"
ADMIN_PROMPT = "Ты — главный текстовый помощник ИЗО АСА. Отвечай кратко."
REPLY_PIECES = ("Привет! ", "Я Qwen.")


class _Counters:
    def __init__(self) -> None:
        self.ollama: list[dict[str, Any]] = []
        self.llama: list[dict[str, Any]] = []
        self.openrouter: list[int] = []


def _configure(monkeypatch, *, llama_enabled: bool, listed: list[str] | None = None) -> None:
    monkeypatch.setenv("LLAMA_CPP_CHAT_ENABLED", "1" if llama_enabled else "0")

    async def status() -> dict[str, Any]:
        return {"ok": True, "models": [{"id": item} for item in (listed or [])]}

    monkeypatch.setattr(phone_chat_module, "fetch_llama_cpp_models_status", status)


def _fake_llama_stream(counters: _Counters):
    async def stream(*, body: dict[str, Any], timeout_seconds: float, **_kwargs):
        counters.llama.append(body)
        for piece in REPLY_PIECES:
            yield piece
    return stream


def _fake_ollama(counters: _Counters):
    async def request(*, body: dict[str, Any], timeout_seconds: float, **_kwargs):
        counters.ollama.append(body)
        reply = "Локальный ответ ИЗО Чат."
        return reply, {"choices": [{"message": {"role": "assistant", "content": reply}}]}
    return request


def _forbidden_openrouter(counters: _Counters):
    async def request(*_args: Any, **_kwargs: Any):
        counters.openrouter.append(1)
        raise AssertionError("a denied paid model must never reach the provider")
    return request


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
            """
        )
        conn.execute("INSERT INTO users (id,plan,role,token_balance) VALUES ('user-1','mini','user',100)")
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


def _client(path, counters: _Counters, chat: dict[str, Any]) -> TestClient:
    async def openrouter_text_models():
        counters.openrouter.append(1)
        return []

    deps = PhoneChatDependencies(
        require_trusted_user=lambda _request: {"legacy_user_id": "user-1", "internal_user_id": "i-1", "session_id": "s-1"},
        assistant_models_config=lambda: {"chat": chat},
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
        usd_rub_snapshot=lambda: {"rate": 100.0},
        openrouter_economy=lambda: {"tokenRub": 5.0},
    )
    app = FastAPI()
    app.include_router(create_phone_chat_router(deps))
    return TestClient(app)


def _base_chat(**overrides: Any) -> dict[str, Any]:
    chat: dict[str, Any] = {
        "enabled": True, "localEnabled": True, "localModel": "qwen4-local",
        "localLabel": "ИЗО Чат", "defaultModel": "local:izo-chat",
        "publishedApiModels": [], "enabledApiModels": [], "apiTokenCosts": {},
        "apiTierAccess": {}, "usageBillingEnabled": False,
    }
    chat.update(overrides)
    return chat


def _post(client: TestClient, *, request_id: str, **extra: Any):
    payload: dict[str, Any] = {
        "messages": [{"role": "user", "content": "Привет!"}],
        "requestId": request_id, "toolChoice": "auto",
    }
    payload.update(extra)
    return client.post("/api/phone/chat", json=payload)


# --- settings normalization: bounded prompt, local-only fallback ---


def test_normalize_bounds_prompt_and_never_falls_back_to_paid() -> None:
    assert len(normalize_chat_config({"systemPrompt": "  x" * 5000})["systemPrompt"]) == 4000
    folded = normalize_chat_config({"systemPrompt": "Раз\x00и  два\n три"})["systemPrompt"]
    assert folded == "Раз и  два  три" and "\x00" not in folded and "\n" not in folded
    assert normalize_chat_config({})["systemPrompt"] == ""
    removed = normalize_chat_config({
        "enabledApiModels": ["provider/model"], "apiTokenCosts": {"provider/model": 0.1},
        "defaultModel": "vendor/removed-model",
    })
    assert removed["defaultModel"] == "local:izo-chat"  # never the paid model
    kept = normalize_chat_config({"defaultModel": f"llama:{QWEN_MODEL}"})
    assert kept["defaultModel"] == f"llama:{QWEN_MODEL}"
    assert normalize_chat_config({"defaultModel": "llama:"})["defaultModel"] == "local:izo-chat"
    silent = normalize_chat_config({
        "localEnabled": False, "enabledApiModels": ["provider/model"],
        "apiTokenCosts": {"provider/model": 0.1}, "defaultModel": "local:izo-chat",
    })
    assert silent["defaultModel"] == ""  # empty default: unnamed fails loudly


# --- catalog: one row per real model id ---


def test_catalog_dedupes_alias_row_when_real_local_models_are_listed(tmp_path, monkeypatch) -> None:
    _configure(monkeypatch, llama_enabled=True, listed=[QWEN_MODEL, SECOND_MODEL])
    counters = _Counters()
    path = str(tmp_path / "catalog.sqlite3")
    _database(path)
    chat = _base_chat(defaultModel=LLAMA_QWEN, systemPrompt=ADMIN_PROMPT)
    with _client(path, counters, chat) as client:
        response = client.get("/api/phone/chat/models")
    assert response.status_code == 200
    body = response.json()
    assert [item["id"] for item in body["models"]] == [LLAMA_QWEN, f"llama:{SECOND_MODEL}"]
    assert body["defaultModel"] == LLAMA_QWEN
    assert ADMIN_PROMPT not in response.text  # the prompt never reaches the public catalog


def test_catalog_keeps_alias_row_when_no_real_local_model_exists(tmp_path, monkeypatch) -> None:
    _configure(monkeypatch, llama_enabled=False)
    counters = _Counters()
    path = str(tmp_path / "catalog-alias.sqlite3")
    _database(path)
    with _client(path, counters, _base_chat()) as client:
        body = client.get("/api/phone/chat/models").json()
    assert [item["id"] for item in body["models"]] == ["local:izo-chat"]
    assert body["defaultModel"] == "local:izo-chat"


def test_catalog_default_fallback_is_local_never_paid(tmp_path, monkeypatch) -> None:
    _configure(monkeypatch, llama_enabled=True, listed=[QWEN_MODEL])
    counters = _Counters()
    path = str(tmp_path / "catalog-fallback.sqlite3")
    _database(path)
    chat = _base_chat(
        defaultModel="provider/paid", publishedApiModels=["provider/paid"],
        enabledApiModels=["provider/paid"], apiTokenCosts={"provider/paid": 0.1},
    )
    with _client(path, counters, chat) as client:
        body = client.get("/api/phone/chat/models").json()
    assert body["defaultModel"] == LLAMA_QWEN
    # Paid model without verified price is completely absent (not available:false)
    paid = next((item for item in body["models"] if item["id"] == "provider/paid"), None)
    assert paid is None, f"Paid model without verified price should be absent, got: {paid}"


# --- unnamed requests resolve the real default; prompt injected exactly once ---


def test_unnamed_request_resolves_default_and_injects_admin_prompt_once(tmp_path, monkeypatch) -> None:
    _configure(monkeypatch, llama_enabled=True, listed=[QWEN_MODEL])
    counters = _Counters()
    monkeypatch.setattr(phone_chat_module, "stream_llama_cpp_chat_message", _fake_llama_stream(counters))
    path = str(tmp_path / "resolve.sqlite3")
    _database(path)
    chat = _base_chat(defaultModel=LLAMA_QWEN, systemPrompt=ADMIN_PROMPT)
    with _client(path, counters, chat) as client:
        response = _post(client, request_id="resolve-1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["provider"], body["modelId"], body["chargedTokens"]) == ("llama-cpp", LLAMA_QWEN, 0)
    assert len(counters.llama) == 1 and counters.llama[0]["model"] == QWEN_MODEL
    messages = counters.llama[0]["messages"]
    system_messages = [item for item in messages if item["role"] == "system"]
    assert len(system_messages) == 1  # exactly once, never duplicated
    assert system_messages[0]["content"] == ADMIN_PROMPT
    assert messages[-1] == {"role": "user", "content": "Привет!"}


def test_default_prompt_is_used_when_admin_prompt_is_absent(tmp_path, monkeypatch) -> None:
    _configure(monkeypatch, llama_enabled=True, listed=[QWEN_MODEL])
    counters = _Counters()
    monkeypatch.setattr(phone_chat_module, "stream_llama_cpp_chat_message", _fake_llama_stream(counters))
    path = str(tmp_path / "default-prompt.sqlite3")
    _database(path)
    with _client(path, counters, _base_chat(defaultModel=LLAMA_QWEN)) as client:
        response = _post(client, request_id="default-prompt-1")
    assert response.status_code == 200, response.text
    system_messages = [item for item in counters.llama[0]["messages"] if item["role"] == "system"]
    assert len(system_messages) == 1
    assert system_messages[0]["content"].startswith("Ты — помощник ИЗО АСА.")


# --- explicit selection stays explicit on every route ---


def test_explicit_selection_wins_over_default(tmp_path, monkeypatch) -> None:
    _configure(monkeypatch, llama_enabled=True, listed=[QWEN_MODEL, SECOND_MODEL])
    counters = _Counters()
    monkeypatch.setattr(phone_chat_module, "stream_llama_cpp_chat_message", _fake_llama_stream(counters))
    path = str(tmp_path / "explicit.sqlite3")
    _database(path)
    with _client(path, counters, _base_chat(defaultModel=LLAMA_QWEN)) as client:
        response = _post(client, request_id="explicit-1", modelId=f"llama:{SECOND_MODEL}")
    assert response.status_code == 200, response.text
    assert response.json()["modelId"] == f"llama:{SECOND_MODEL}"
    assert counters.llama[0]["model"] == SECOND_MODEL


def test_explicit_alias_selection_still_uses_the_local_chat(tmp_path, monkeypatch) -> None:
    _configure(monkeypatch, llama_enabled=True, listed=[QWEN_MODEL])
    counters = _Counters()
    monkeypatch.setattr(phone_chat_module, "request_ollama_chat_message", _fake_ollama(counters))
    path = str(tmp_path / "alias-explicit.sqlite3")
    _database(path)
    with _client(path, counters, _base_chat(defaultModel=LLAMA_QWEN)) as client:
        response = _post(client, request_id="alias-explicit-1", modelId="local:izo-chat")
    assert response.status_code == 200, response.text
    assert response.json()["provider"] == "local"
    assert counters.ollama[0]["model"] == "qwen4-local"
    assert counters.llama == [] and counters.openrouter == []


# --- removed default and denied paid: loud failure, zero outbound ---


def test_removed_default_resolves_local_and_never_touches_paid(tmp_path, monkeypatch) -> None:
    _configure(monkeypatch, llama_enabled=False)
    counters = _Counters()
    monkeypatch.setattr(phone_chat_module, "request_ollama_chat_message", _fake_ollama(counters))
    path = str(tmp_path / "removed-default.sqlite3")
    _database(path)
    chat = normalize_chat_config({
        "enabledApiModels": ["provider/model"], "apiTokenCosts": {"provider/model": 0.1},
        "defaultModel": "vendor/removed-model",
    })
    with _client(path, counters, chat) as client:
        response = _post(client, request_id="removed-default-1")
    assert response.status_code == 200, response.text
    assert response.json()["provider"] == "local"
    assert len(counters.ollama) == 1
    assert counters.openrouter == [] and counters.llama == []


def test_no_local_and_no_default_fails_loudly_with_zero_outbound(tmp_path, monkeypatch) -> None:
    _configure(monkeypatch, llama_enabled=False)
    counters = _Counters()
    monkeypatch.setattr(phone_chat_module, "request_ollama_chat_message", _fake_ollama(counters))
    monkeypatch.setattr(phone_chat_module, "stream_llama_cpp_chat_message", _fake_llama_stream(counters))
    path = str(tmp_path / "no-default.sqlite3")
    _database(path)
    chat = normalize_chat_config({
        "localEnabled": False, "enabledApiModels": ["provider/model"],
        "apiTokenCosts": {"provider/model": 0.1}, "defaultModel": "local:izo-chat",
    })
    with _client(path, counters, chat) as client:
        response = _post(client, request_id="no-default-1")
    assert response.status_code == 400 and "отключена" in response.json()["detail"]
    assert counters.ollama == [] and counters.llama == [] and counters.openrouter == []
    with _connect(path)() as conn:
        assert conn.execute("SELECT COUNT(*) FROM phone_chat_requests").fetchone()[0] == 0


def test_denied_paid_model_makes_zero_outbound_calls(tmp_path, monkeypatch) -> None:
    _configure(monkeypatch, llama_enabled=False)
    counters = _Counters()
    monkeypatch.setattr(phone_chat_module, "request_openrouter_chat_completion", _forbidden_openrouter(counters))
    path = str(tmp_path / "denied.sqlite3")
    _database(path)
    chat = _base_chat(
        publishedApiModels=["provider/model"], enabledApiModels=["provider/model"],
        apiTokenCosts={"provider/model": 0.1}, apiTierAccess={"mini": []},  # mini has no access
    )
    with _client(path, counters, chat) as client:
        response = _post(client, request_id="denied-1", modelId="provider/model")
    assert response.status_code == 400 and "тарифе" in response.json()["detail"]
    assert counters.openrouter == [] and counters.llama == [] and counters.ollama == []


# --- history and thread aliases survive without row rewrites ---


def test_thread_alias_resolves_and_history_rows_stay_untouched(tmp_path, monkeypatch) -> None:
    _configure(monkeypatch, llama_enabled=True, listed=[QWEN_MODEL])
    counters = _Counters()
    monkeypatch.setattr(phone_chat_module, "request_ollama_chat_message", _fake_ollama(counters))
    path = str(tmp_path / "thread-alias.sqlite3")
    _database(path)
    with _client(path, counters, _base_chat(defaultModel=LLAMA_QWEN)) as client:
        created = client.post("/api/phone/chat/threads", json={"title": "Старый чат", "chatModelId": "local:izo-chat"})
        assert created.status_code == 200
        thread_id = str(created.json()["thread"]["id"])
        response = _post(client, request_id="thread-alias-1", threadId=thread_id)
        assert response.status_code == 200, response.text
        assert response.json()["provider"] == "local"
        messages = client.get(f"/api/phone/chat/threads/{thread_id}/messages").json()["messages"]
        with _connect(path)() as conn:
            stored = conn.execute(
                "SELECT chat_model_id FROM phone_chat_threads WHERE id = ?", (thread_id,)
            ).fetchone()
    assert [item["role"] for item in messages] == ["user", "assistant"]
    assert str(stored["chat_model_id"]) == "local:izo-chat"  # no rewrite of historical rows
    assert counters.llama == [] and counters.openrouter == []

def test_save_admin_defaults_only_applies_supplied_fields_to_current_sqlite_snapshot(tmp_path):
    db_path = tmp_path / "chat-defaults.sqlite3"

    def connect():
        return sqlite3.connect(db_path)

    def normalize(stored):
        return {"chat": normalize_chat_config(stored.get("chat"))}

    with connect() as conn:
        conn.execute("CREATE TABLE admin_settings (key TEXT PRIMARY KEY, value_json TEXT, updated_at TEXT)")
        initial = {"chat": {"defaultModel": "local:izo-chat", "systemPrompt": "old"}, "voice": {"key": "original"}}
        conn.execute("INSERT INTO admin_settings VALUES ('assistant_models', ?, 't0')", (json.dumps(initial),))
    updated = {"chat": {"defaultModel": "llama:newer", "systemPrompt": "old", "apiTokenCosts": {"example/model": 2}},
               "voice": {"key": "new"}, "improve": {"route": "local"}, "future": {"number": 7}}
    with connect() as conn:
        conn.execute("UPDATE admin_settings SET value_json = ? WHERE key = 'assistant_models'", (json.dumps(updated),))
    result = chat_model_defaults.save_admin_chat_defaults(connect, {"systemPrompt": "  A\nB  "}, normalize)
    assert result["settings"] == {"systemPrompt": "A B"}
    updated["chat"]["systemPrompt"] = "A B"
    with connect() as conn:
        assert json.loads(conn.execute("SELECT value_json FROM admin_settings").fetchone()[0]) == updated
    result = chat_model_defaults.save_admin_chat_defaults(connect, {"defaultModel": LLAMA_QWEN}, normalize)
    assert result["settings"] == {"defaultModel": LLAMA_QWEN}
    updated["chat"]["defaultModel"] = LLAMA_QWEN
    with pytest.raises(HTTPException) as err:
        chat_model_defaults.save_admin_chat_defaults(connect, {"defaultModel": LLAMA_QWEN, "apiTokenCosts": {}}, normalize)
    assert err.value.status_code == 422
    with connect() as conn:
        assert json.loads(conn.execute("SELECT value_json FROM admin_settings").fetchone()[0]) == updated
    policy = {"enabled": False, "maxResults": 3, "allowedDomains": ["RFC-EDITOR.ORG.", "rfc-editor.org"], "blockedDomains": ["news.example.com"]}
    expected = {**policy, "allowedDomains": ["rfc-editor.org"]}
    result = chat_model_defaults.save_admin_chat_defaults(connect, {"webSearch": policy}, normalize)
    assert result["settings"] == {"webSearch": expected}
    updated["chat"]["webSearch"] = expected
    with connect() as conn:
        assert json.loads(conn.execute("SELECT value_json FROM admin_settings").fetchone()[0]) == updated



def test_web_search_defaults_and_stored_policy_are_bounded():
    expected = {"enabled": True, "maxResults": 5, "allowedDomains": [], "blockedDomains": []}
    assert normalize_chat_config({})["webSearch"] == expected
    assert normalize_chat_config({"webSearch": {"enabled": "false", "maxResults": True, "allowedDomains": [None, "RFC-EDITOR.ORG."], "blockedDomains": "bad"}})["webSearch"] == {
        **expected, "allowedDomains": ["rfc-editor.org"],
    }


@pytest.mark.parametrize("override", [
    {"enabled": "false"}, {"maxResults": True}, {"maxResults": 6}, {"socket": "/tmp/sock"},
    {"allowedDomains": ["https://example.org"]}, {"allowedDomains": ["*.example.org"]},
    {"allowedDomains": ["10.0.0.1"]}, {"allowedDomains": ["gateway.local"]},
    {"allowedDomains": ["example.org:8080"]}, {"blockedDomains": ["bad..example.org"]},
    {"blockedDomains": ["example.org"] * 17},
])
def test_web_search_patch_must_reject_invalid_values_before_writing(override):
    policy = {"enabled": False, "maxResults": 3, "allowedDomains": [], "blockedDomains": []}
    with pytest.raises(HTTPException) as error:
        chat_model_defaults.save_admin_chat_defaults(lambda: pytest.fail("opens database"), {"webSearch": {**policy, **override}}, lambda value: value)
    assert error.value.status_code == 422
