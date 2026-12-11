"""Incremental streaming E2E for the llama-only chat slice (LOCAL-QWEN-STREAM-001).

Drives the real phone-chat router and lifecycle against a deterministic
loopback upstream that emits two non-blank pieces with a delay, so the tests
prove incremental delivery order and timing — not just a final buffer. The
paid-provider stubs stay untouched on this route.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_phone_chat_llama_cpp import (
    LLAMA_MODEL_ID,
    MODEL_ID,
    _app,
    _configure,
    _connect,
    _create_thread,
    _database,
    _deps,
)

PIECE_ONE = "Первая часть ответа. "
PIECE_TWO = "Вторая часть ответа."
FULL_REPLY = PIECE_ONE + PIECE_TWO
PIECE_DELAY_SECONDS = 0.25


class _StreamState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.models_calls = 0
        self.chat_calls = 0
        self.mode = "ok"  # ok | empty | role | eof | error


class _StreamHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args: Any) -> None:
        pass

    def _state(self) -> _StreamState:
        return self.server.state  # type: ignore[attr-defined,no-any-return]

    def do_GET(self) -> None:
        if self.path != "/v1/models":
            self.send_error(404)
            return
        state = self._state()
        with state.lock:
            state.models_calls += 1
        payload = json.dumps({"object": "list", "data": [{"id": MODEL_ID, "owned_by": "local"}]}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _chunk(self, delta: dict[str, Any]) -> bytes:
        return f"data: {json.dumps({'choices': [{'delta': delta}]}, ensure_ascii=False)}\n\n".encode()

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        length = int(self.headers.get("content-length") or 0)
        self.rfile.read(length)
        state = self._state()
        with state.lock:
            state.chat_calls += 1
            mode = state.mode
        if mode == "error":
            self.send_response(500)
            self.send_header("content-length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        if mode == "ok":
            self.wfile.write(self._chunk({"content": PIECE_ONE}))
            self.wfile.flush()
            time.sleep(PIECE_DELAY_SECONDS)
            self.wfile.write(self._chunk({"content": PIECE_TWO}))
            self.wfile.write(b"data: [DONE]\n\n")
        elif mode == "role":
            # Role-only chunk carries no text: never a completed answer.
            self.wfile.write(self._chunk({"role": "assistant"}))
            self.wfile.write(b"data: [DONE]\n\n")
        elif mode == "eof":
            # Premature EOF: one piece then close without [DONE].
            self.wfile.write(self._chunk({"content": PIECE_ONE}))
        self.wfile.flush()


@pytest.fixture
def stream_server():
    state = _StreamState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StreamHandler)
    server.state = state  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@contextlib.contextmanager
def _serving(app: FastAPI) -> Iterator[str]:
    """Run the app on a real loopback port so SSE chunks arrive incrementally.

    TestClient collects the whole body before iteration, which would destroy
    the timing evidence; uvicorn on 127.0.0.1 delivers each event as it is
    produced, exactly like the production transport.
    """

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", ws="none"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    if not server.started:
        raise RuntimeError("uvicorn did not start")
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def _stream_payload(*, request_id: str, thread_id: str, content: str = "Привет, Qwen?", model_id: str = LLAMA_MODEL_ID, tool_choice: str = "auto") -> dict[str, Any]:
    return {
        "messages": [{"role": "user", "content": content}],
        "modelId": model_id,
        "requestId": request_id,
        "toolChoice": tool_choice,
        "threadId": thread_id,
    }


def _read_stream(response) -> tuple[list[tuple[str, float]], list[str]]:
    """Return ([(event, monotonic_time)], [data strings]) from a live SSE body."""

    events: list[tuple[str, float]] = []
    payloads: list[str] = []
    current = ""
    for raw in response.iter_lines():
        line = raw.decode() if isinstance(raw, bytes) else str(raw)
        if line.startswith("event: "):
            current = line[len("event: "):].strip()
        elif line.startswith("data: "):
            events.append((current, time.monotonic()))
            payloads.append(line[len("data: "):])
    return events, payloads


def test_first_delta_is_visible_before_second_piece_and_terminal_done(tmp_path, monkeypatch, stream_server) -> None:
    state, base_url = stream_server
    _configure(monkeypatch, base_url, enabled=True)
    path = tmp_path / "stream-e2e.sqlite3"
    _database(path)
    openrouter_calls: list[int] = []

    app = _app(_deps(path, openrouter_calls=openrouter_calls))
    with _serving(app) as base, httpx.Client(base_url=base, timeout=30) as client:
        thread_response = client.post("/api/phone/chat/threads", json={"title": "Qwen", "chatModelId": LLAMA_MODEL_ID})
        assert thread_response.status_code == 200
        thread_id = str(thread_response.json()["thread"]["id"])
        with client.stream(
            "POST",
            "/api/phone/chat/stream",
            json=_stream_payload(request_id="request-stream-1", thread_id=thread_id),
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            events, payloads = _read_stream(response)
        persisted = client.get(f"/api/phone/chat/threads/{thread_id}/messages")

    kinds = [event for event, _when in events]
    assert kinds == ["delta", "delta", "done"]
    deltas = [json.loads(item) for item in payloads[:2]]
    assert deltas[0]["text"] == PIECE_ONE
    assert deltas[1]["text"] == PIECE_TWO
    one_at = events[0][1]
    two_at = events[1][1]
    done_at = events[2][1]
    # The first piece must be observed before the second arrives, with the
    # configured delay between them, and only then the terminal event.
    assert one_at < two_at
    assert two_at - one_at >= PIECE_DELAY_SECONDS / 2
    assert done_at >= two_at
    done = json.loads(payloads[2])
    assert done["reply"] == FULL_REPLY
    assert done["provider"] == "llama-cpp"
    assert done["chargedTokens"] == 0
    assert done["tokenKind"] == "free"
    assert done["messageId"]

    messages = persisted.json()["messages"]
    assert [item["content"] for item in messages] == ["Привет, Qwen?", FULL_REPLY]
    assert state.models_calls == 1
    assert state.chat_calls == 1
    assert openrouter_calls == []


def test_repeated_request_id_replays_saved_result_without_second_inference(tmp_path, monkeypatch, stream_server) -> None:
    state, base_url = stream_server
    _configure(monkeypatch, base_url, enabled=True)
    path = tmp_path / "stream-replay.sqlite3"
    _database(path)

    with TestClient(_app(_deps(path))) as client:
        thread_id = _create_thread(client)
        payload = _stream_payload(request_id="request-stream-replay", thread_id=thread_id)
        with client.stream("POST", "/api/phone/chat/stream", json=payload) as response:
            first_events, first_payloads = _read_stream(response)
        with client.stream("POST", "/api/phone/chat/stream", json=payload) as response:
            assert response.status_code == 200
            replay_events, replay_payloads = _read_stream(response)

    assert [event for event, _when in first_events] == ["delta", "delta", "done"]
    # Replay is a single terminal event with the identical saved response.
    assert [event for event, _when in replay_events] == ["done"]
    assert json.loads(replay_payloads[0]) == json.loads(first_payloads[2])
    assert state.chat_calls == 1


def test_conflicting_payload_for_same_request_id_is_rejected_before_stream(tmp_path, monkeypatch, stream_server) -> None:
    state, base_url = stream_server
    _configure(monkeypatch, base_url, enabled=True)
    path = tmp_path / "stream-conflict.sqlite3"
    _database(path)

    with TestClient(_app(_deps(path))) as client:
        thread_id = _create_thread(client)
        with client.stream(
            "POST",
            "/api/phone/chat/stream",
            json=_stream_payload(request_id="request-stream-conflict", thread_id=thread_id, content="Первый вопрос"),
        ) as response:
            _read_stream(response)
        conflict = client.post(
            "/api/phone/chat/stream",
            json=_stream_payload(request_id="request-stream-conflict", thread_id=thread_id, content="Другой вопрос"),
        )

    assert conflict.status_code == 409
    assert conflict.headers["content-type"].startswith("application/json")
    assert "requestId" in conflict.json()["detail"]
    assert state.chat_calls == 1


@pytest.mark.parametrize(
    ("mode", "model_id", "enabled"),
    [
        ("ok", "local:izo-chat", True),  # not a llama model
        ("ok", "llama:not-listed", True),  # unlisted exact identity
        ("error", LLAMA_MODEL_ID, False),  # transport disabled
    ],
)
def test_rejected_models_never_reach_inference(tmp_path, monkeypatch, stream_server, mode, model_id, enabled) -> None:
    state, base_url = stream_server
    state.mode = mode
    _configure(monkeypatch, base_url, enabled=enabled)
    path = tmp_path / f"stream-reject-{model_id}-{enabled}.sqlite3"
    _database(path)

    with TestClient(_app(_deps(path))) as client:
        thread_id = _create_thread(client)
        response = client.post(
            "/api/phone/chat/stream",
            json=_stream_payload(request_id=f"request-stream-reject-{model_id}", thread_id=thread_id, model_id=model_id),
        )

    assert response.status_code == 400
    assert state.chat_calls == 0
    with _connect(path)() as conn:
        assert conn.execute("SELECT COUNT(*) FROM phone_chat_requests").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM phone_chat_messages").fetchone()[0] == 0


def test_forced_image_tool_is_rejected_before_claim(tmp_path, monkeypatch, stream_server) -> None:
    state, base_url = stream_server
    _configure(monkeypatch, base_url, enabled=True)
    path = tmp_path / "stream-tool.sqlite3"
    _database(path)

    with TestClient(_app(_deps(path))) as client:
        thread_id = _create_thread(client)
        response = client.post(
            "/api/phone/chat/stream",
            json=_stream_payload(request_id="request-stream-tool", thread_id=thread_id, tool_choice="generate_image"),
        )

    assert response.status_code == 400
    assert state.chat_calls == 0
    with _connect(path)() as conn:
        assert conn.execute("SELECT COUNT(*) FROM phone_chat_requests").fetchone()[0] == 0


def test_unauthorized_stream_makes_no_local_or_paid_calls(tmp_path, monkeypatch, stream_server) -> None:
    state, base_url = stream_server
    _configure(monkeypatch, base_url, enabled=True)
    path = tmp_path / "stream-auth.sqlite3"
    _database(path)
    openrouter_calls: list[int] = []

    with TestClient(_app(_deps(path, trusted=False, openrouter_calls=openrouter_calls))) as client:
        response = client.post(
            "/api/phone/chat/stream",
            json=_stream_payload(request_id="request-stream-auth", thread_id="ab" * 16),
        )

    assert response.status_code == 401
    assert state.models_calls == 0
    assert state.chat_calls == 0
    assert openrouter_calls == []


@pytest.mark.parametrize("mode", ["empty", "role", "eof", "error"])
def test_failed_streams_emit_error_and_never_complete(tmp_path, monkeypatch, stream_server, mode) -> None:
    state, base_url = stream_server
    _configure(monkeypatch, base_url, enabled=True)
    state.mode = mode
    path = tmp_path / f"stream-fail-{mode}.sqlite3"
    _database(path)

    with TestClient(_app(_deps(path))) as client:
        thread_id = _create_thread(client)
        with client.stream(
            "POST",
            "/api/phone/chat/stream",
            json=_stream_payload(request_id=f"request-stream-fail-{mode}", thread_id=thread_id),
        ) as response:
            events, payloads = _read_stream(response)
        persisted = client.get(f"/api/phone/chat/threads/{thread_id}/messages")

    kinds = [event for event, _when in events]
    assert "done" not in kinds
    assert "error" in kinds
    error = json.loads(payloads[kinds.index("error")])
    assert error["status"] == 502
    assert state.chat_calls == 1
    assert persisted.json()["messages"] == []
    with _connect(path)() as conn:
        row = conn.execute("SELECT state,error_status FROM phone_chat_requests").fetchone()
        assert row["state"] == "failed"
        assert row["error_status"] == 502
        assert conn.execute("SELECT COUNT(*) FROM phone_chat_messages").fetchone()[0] == 0
        assert conn.execute("SELECT COALESCE(SUM(delta),0) FROM token_ledger").fetchone()[0] == 0
        assert conn.execute("SELECT token_balance FROM users WHERE id='user-1'").fetchone()[0] == 100