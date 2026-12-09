"""Local acceptance harness for the desktop-chat streaming slice.

Runs a real phone-chat router (real lifecycle + real SQLite) against a
deterministic loopback llama.cpp upstream that emits two non-blank pieces
with a delay, plus the minimal authenticated-shell stubs the desktop chat
needs. Used only by frontend/e2e-desktop-chat-stream.mjs; never deployed.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PIECE_ONE = "Первая часть ответа от локального Qwen. "
PIECE_TWO = "Вторая часть ответа полностью собрана и сохранена."
MODEL_ID = "qwen3-35b-xl"
PIECE_DELAY_SECONDS = 0.8


class _UpstreamHandler(BaseHTTPRequestHandler):
    calls: dict[str, int] = {"models": 0, "chat": 0}

    def log_message(self, *_args: Any) -> None:
        pass

    def do_GET(self) -> None:
        if self.path != "/v1/models":
            self.send_error(404)
            return
        self.__class__.calls["models"] += 1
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
        self.rfile.read(length)
        self.__class__.calls["chat"] += 1
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for index, piece in enumerate((PIECE_ONE, PIECE_TWO)):
            if index:
                time.sleep(PIECE_DELAY_SECONDS)
            chunk = json.dumps({"choices": [{"delta": {"content": piece}}]}, ensure_ascii=False)
            self.wfile.write(f"data: {chunk}\n\n".encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def _prepare_database(path: str) -> None:
    from app.database import PHONE_CHAT_HISTORY_SCHEMA_SQL, PHONE_CHAT_REQUEST_LIFECYCLE_SCHEMA_SQL

    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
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
            CREATE TABLE IF NOT EXISTS token_ledger (
              id TEXT PRIMARY KEY,
              user_id TEXT NOT NULL,
              delta INTEGER NOT NULL,
              reason TEXT NOT NULL,
              meta_json TEXT,
              created_at TEXT NOT NULL
            );
            """
        )
        conn.execute("INSERT OR IGNORE INTO users (id,token_balance) VALUES ('e2e-user',100)")
        conn.executescript(PHONE_CHAT_REQUEST_LIFECYCLE_SCHEMA_SQL)
        conn.executescript(PHONE_CHAT_HISTORY_SCHEMA_SQL)


def _connect(path: str):
    def connect() -> sqlite3.Connection:
        conn = sqlite3.connect(path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    return connect


def build_app(db_path: str):
    from fastapi import FastAPI

    from app.api.routers.phone_chat import PhoneChatDependencies, create_phone_chat_router
    from app.services import chat_request_lifecycle

    def trusted_user(_request):
        return {"legacy_user_id": "e2e-user", "internal_user_id": "e2e-internal", "session_id": "e2e-session"}

    deps = PhoneChatDependencies(
        require_trusted_user=trusted_user,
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
        }},
        openrouter_headers=lambda: {},
        record_openrouter_availability=lambda _status: None,
        record_event=lambda *_args, **_kwargs: None,
        openrouter_text_models=lambda: [],
        request_lifecycle=chat_request_lifecycle.ChatRequestLifecycle(
            connect=_connect(db_path),
            get_tariffs=lambda _conn: {"mini": {"daily_tokens": 25}},
            reconcile_tariff=lambda *_args, **_kwargs: None,
        ),
        connect_db=_connect(db_path),
        usd_rub_snapshot=lambda: {},
        openrouter_economy=lambda: {},
    )
    app = FastAPI()
    app.include_router(create_phone_chat_router(deps))

    @app.get("/api/auth/bootstrap-v2")
    async def bootstrap() -> dict[str, Any]:
        return {"installation_id": "e2e-stream", "anonymous_id": "e2e-stream"}

    @app.get("/api/auth/capabilities-v2")
    async def capabilities() -> dict[str, Any]:
        return {"password_login_available": True}

    @app.get("/api/auth/session/refresh-v2")
    @app.get("/api/me-v2")
    async def me() -> dict[str, Any]:
        return {
            "internal_user_id": "e2e-internal",
            "profile": {"display_name": "E2E Пользователь"},
            "account": {"role": "user", "plan": "mini", "token_balance": 20, "daily_tokens_limit": 25, "daily_tokens_remaining": 24},
        }

    @app.get("/api/tariffs")
    async def tariffs() -> dict[str, Any]:
        return {"tariffs": {}}

    @app.get("/api/models")
    async def models() -> dict[str, Any]:
        return {"ok": True, "profiles": []}

    @app.get("/api/model-access")
    async def model_access() -> dict[str, Any]:
        return {"modes": {}}

    @app.get("/api/video/config")
    async def video_config() -> dict[str, Any]:
        return {"modes": {}, "videoSlots": 0}

    @app.get("/api/{rest:path}")
    async def fallback(_rest: str) -> dict[str, Any]:
        return {"ok": True, "items": []}

    @app.get("/e2e-state")
    async def state() -> dict[str, Any]:
        with _connect(db_path)() as conn:
            rows = conn.execute(
                "SELECT request_id,state,error_status FROM phone_chat_requests ORDER BY rowid"
            ).fetchall()
        return {
            "requests": [dict(row) for row in rows],
            "upstream": dict(_UpstreamHandler.calls),
        }

    return app


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8123)
    parser.add_argument("--db", required=True)
    args = parser.parse_args()

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), _UpstreamHandler)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    os.environ["LLAMA_CPP_CHAT_ENABLED"] = "1"
    os.environ["LLAMA_CPP_BASE_URL"] = f"http://127.0.0.1:{upstream.server_address[1]}"
    _prepare_database(args.db)

    import uvicorn

    uvicorn.run(build_app(args.db), host="127.0.0.1", port=args.port, log_level="warning", ws="none")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())