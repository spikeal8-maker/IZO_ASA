"""Local acceptance harness for IZO-CHAT-MODEL-ADMIN-UI-001 (never deployed). Runs the REAL backend
composition shell (trusted-admin boundary, assistant_models settings route, phone-chat router, SQLite)
against fake loopback fixtures: llama.cpp streaming two pieces + resident Ollama. Used by
frontend/e2e-izo-chat-admin-ui-001.mjs; started twice against the SAME database path to prove saved
defaults survive a restart. No real providers."""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

MODEL_ID = "qwen3-35b-xl"
PIECE_ONE = "Первая часть ответа ИЗОчат. "
PIECE_TWO = "Вторая часть ответа собрана полностью."
PIECE_DELAY_SECONDS = 0.5
ADMIN_INTERNAL_ID = "e2e-izochat-admin"
ADMIN_LEGACY_ID = "e2e-izochat-admin-legacy"
# The enabled API alternative served by the fake public catalog fixture.
ALT_MODEL = "deepseek/deepseek-v4-flash"
# Set by main(): the raw body of the latest fake-llama chat request is written
# here so the fixture can assert the exact model and single system prompt.
_LAST_CHAT_PATH = ""


class _LlamaUpstreamHandler(BaseHTTPRequestHandler):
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
        payload = self.rfile.read(length)
        self.__class__.calls["chat"] += 1
        if _LAST_CHAT_PATH:
            Path(_LAST_CHAT_PATH).write_bytes(payload)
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


class _OllamaUpstreamHandler(BaseHTTPRequestHandler):
    """Fake Ollama whose only model is already resident (no warm-up traffic)."""

    def log_message(self, *_args: Any) -> None:
        pass

    def _json(self, payload: dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/api/tags":
            self._json({"models": [{"name": "gemma4:12b", "size": 1}]})
        elif self.path == "/api/ps":
            self._json({"models": [{"name": "gemma4:12b", "expires_at": "never"}]})
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        if self.path != "/api/chat":
            self.send_error(404)
            return
        length = int(self.headers.get("content-length") or 0)
        self.rfile.read(length)
        self._json({"message": {"role": "assistant", "content": "готово"}, "done": True})


class _OpenRouterUpstreamHandler(BaseHTTPRequestHandler):
    """Fake public OpenRouter text catalog: one deterministic priced model.

    The catalog fetch is keyless by design, so this fixture never touches the
    real provider; the price only makes the enabled API row honestly available
    as an explicitly selectable alternative in the chat picker.
    """

    def log_message(self, *_args: Any) -> None:
        pass

    def do_GET(self) -> None:
        payload = json.dumps({"data": [{
            "id": ALT_MODEL,
            "name": "DeepSeek V4 Flash",
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            "pricing": {"prompt": "0.0000003", "completion": "0.0000006"},
            "context_length": 128000,
        }]}, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def _serve(handler: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _seed_admin(main: Any) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with main.db() as conn:
        existing = conn.execute(
            "SELECT internal_user_id FROM users WHERE internal_user_id = ?", (ADMIN_INTERNAL_ID,)
        ).fetchone()
        if not existing:
            conn.execute(
                "INSERT INTO users (id, internal_user_id, username, first_name, language, role, "
                "created_at, last_login_at, banned, last_seen_at) "
                "VALUES (?, ?, ?, 'E2E', 'ru', 'admin', ?, ?, ?, ?)",
                (ADMIN_LEGACY_ID, ADMIN_INTERNAL_ID, "e2e-admin", now, now, 0, now),
            )
    # A fresh exchange snapshot keeps admin economics deterministic and offline.
    main._save_setting("exchange_usd_rub", {
        "rate": 80.0,
        "currency": "USD",
        "base": "RUB",
        "source": "e2e-fixture",
        "sourceUrl": "test://exchange",
        "sourceDate": now[:10],
        "fetchedAt": now,
        "fetched_date": now[:10],
        "fallback": False,
    })


def main() -> int:
    global _LAST_CHAT_PATH  # noqa: PLW0603
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--db", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--web-origin", required=True)
    args = parser.parse_args()

    _LAST_CHAT_PATH = f"{args.state}.lastchat.json"
    llama = _serve(_LlamaUpstreamHandler)
    ollama = _serve(_OllamaUpstreamHandler)
    openrouter = _serve(_OpenRouterUpstreamHandler)
    media_dir = f"{args.db}.media"
    os.environ["DATABASE_URL"] = args.db
    os.environ["MEDIA_DIR"] = media_dir
    # The Vite dev proxy rewrites the request Origin to the canonical local
    # development origin (http://127.0.0.1:5173), so the CSRF/CORS allowlist
    # must keep those defaults alongside the fixture's own web origin.
    os.environ["CORS_ALLOWED_ORIGINS"] = ",".join((
        args.web_origin,
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ))
    os.environ["LLAMA_CPP_CHAT_ENABLED"] = "1"
    os.environ["LLAMA_CPP_BASE_URL"] = f"http://127.0.0.1:{llama.server_address[1]}"
    os.environ["OLLAMA_BASE_URL"] = f"http://127.0.0.1:{ollama.server_address[1]}"
    os.environ["OPENROUTER_BASE_URL"] = f"http://127.0.0.1:{openrouter.server_address[1]}"
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    Path(media_dir).mkdir(parents=True, exist_ok=True)

    import main as backend  # noqa: PLC0415  (import only after the env is isolated)

    backend.init_db()
    _seed_admin(backend)
    session = backend.create_auth_session(ADMIN_INTERNAL_ID, ADMIN_LEGACY_ID, provider="telegram", platform="e2e")
    state_path = Path(args.state)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({
        "sessionToken": session["session_token"],
        "cookieName": "onenode_session",
        "internalUserId": ADMIN_INTERNAL_ID,
        "llamaModel": MODEL_ID,
        "pieceOne": PIECE_ONE,
        "pieceTwo": PIECE_TWO,
    }, ensure_ascii=False), encoding="utf-8")

    import uvicorn  # noqa: PLC0415

    uvicorn.run(backend.app, host="127.0.0.1", port=args.port, log_level="warning", ws="none")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
