"""Opt-in private Unix-socket transport contract for the Polza app client.

The closed-deployment transport is explicit and opt-in: with
``POLZA_PRIVATE_SOCK_PATH`` unset the client keeps its existing default
behaviour, and with it set every fixed method/path (GET /models,
POST /chat/completions) runs through a transport bound to that absolute
socket path. A connection failure fails closed and never retries over the
direct/cloud route (no silent fallback). The API key is only sent as the
Authorization header and is never echoed by these modules.

Every transport-level case here uses a deterministic in-process fake or a
local mock Unix-socket server: no Docker, no real network, no real key.
The real-socket case runs wherever AF_UNIX exists (Linux CI) and is
explicitly unavailable on hosts without it.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
from types import SimpleNamespace

import httpx
import pytest

from app.integrations import polza
from app.integrations.polza import (
    POLZA_BASE_URL,
    POLZA_PRIVATE_SOCK_ENV,
    PolzaTransportError,
    fetch_polza_models,
    private_transport_from_env,
    request_polza_chat_completion,
)

FAKE_KEY = "pza_synthetic_private_transport_value"
PINNED_MODEL = "openai/gpt-4o"
CATALOG_PAYLOAD = {"data": [{"id": PINNED_MODEL, "name": "GPT-4o"}]}
MAX_TOKENS_VALUE = 512


class RecordingTransport(httpx.AsyncBaseTransport):
    """Deterministic fake private transport: records, replies canned, no sockets."""

    def __init__(self, status: int = 200, payload: object = None, raw: bytes = b"", fail: Exception | None = None):
        self.status = status
        self.payload = payload
        self.raw = raw
        self.fail = fail
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail is not None:
            raise self.fail
        body = self.raw if self.raw else json.dumps(self.payload).encode("utf-8")
        return httpx.Response(self.status, headers={"content-type": "application/json"}, content=body)


@pytest.fixture
def sock_env(monkeypatch, tmp_path):
    path = str(tmp_path / "polza-private.sock")
    monkeypatch.setenv(POLZA_PRIVATE_SOCK_ENV, path)
    # Fake-transport cases exercise the request contract on any host: make the
    # module-level family guard see AF_UNIX without touching the real socket.
    monkeypatch.setattr(polza, "socket", SimpleNamespace(AF_UNIX=getattr(socket, "AF_UNIX", object())))
    return path


def test_default_is_opt_out(monkeypatch):
    monkeypatch.delenv(POLZA_PRIVATE_SOCK_ENV, raising=False)
    assert private_transport_from_env() is None


def test_injected_transport_keeps_fixed_public_https(monkeypatch, sock_env):
    recorder = RecordingTransport(payload=CATALOG_PAYLOAD)
    monkeypatch.setattr(polza.httpx, "AsyncHTTPTransport", lambda **kwargs: pytest.fail("unexpected socket"))
    asyncio.run(fetch_polza_models(api_key=FAKE_KEY, transport=recorder))
    assert str(recorder.requests[0].url) == POLZA_BASE_URL + "/models"


def test_empty_value_is_opt_out(monkeypatch):
    monkeypatch.setenv(POLZA_PRIVATE_SOCK_ENV, "   ")
    assert private_transport_from_env() is None


def test_relative_path_fails_closed(monkeypatch):
    monkeypatch.setenv(POLZA_PRIVATE_SOCK_ENV, "relative/polza.sock")
    with pytest.raises(ValueError, match="POLZA_PRIVATE_SOCK_INVALID"):
        private_transport_from_env()


@pytest.mark.parametrize("configured", [None, "   ", "relative.sock"])
def test_missing_or_invalid_chat_socket_never_attempts_http(monkeypatch, configured):
    error = "POLZA_PRIVATE_SOCK_REQUIRED"
    if configured is None:
        monkeypatch.delenv(POLZA_PRIVATE_SOCK_ENV, raising=False)
    else:
        monkeypatch.setenv(POLZA_PRIVATE_SOCK_ENV, configured)
        if configured.strip():
            error = "POLZA_PRIVATE_SOCK_INVALID"
    monkeypatch.setattr(polza.httpx, "AsyncHTTPTransport", lambda **kwargs: pytest.fail("unexpected direct transport"))
    injected = RecordingTransport()
    for transport in (None, injected):
        with pytest.raises(ValueError, match=error):
            asyncio.run(request_polza_chat_completion(
                api_key=FAKE_KEY, model_id=PINNED_MODEL, messages=[{"role":"user","content":"hi"}],
                max_tokens=MAX_TOKENS_VALUE, transport=transport,
            ))
    assert not injected.requests


@pytest.mark.parametrize("status", [401, 403])
def test_chat_relay_denial_never_retries_or_echoes_secret(monkeypatch, sock_env, status):
    recorder = RecordingTransport(status=status, payload={"error":{"message":FAKE_KEY}})
    monkeypatch.setattr(polza.httpx, "AsyncHTTPTransport", lambda **kwargs: recorder)
    with pytest.raises(PolzaTransportError) as ex:
        asyncio.run(request_polza_chat_completion(
            api_key=FAKE_KEY, model_id=PINNED_MODEL, messages=[{"role":"user","content":"hi"}], max_tokens=4,
        ))
    assert ex.value.status_code == status and FAKE_KEY not in str(ex.value)
    assert len(recorder.requests) == 1 and recorder.requests[0].url.host == "polza-relay.invalid"


@pytest.mark.skipif(hasattr(socket, "AF_UNIX"), reason="only meaningful on hosts without AF_UNIX")
def test_missing_unix_family_fails_closed_before_any_connection(monkeypatch, tmp_path):
    monkeypatch.setenv(POLZA_PRIVATE_SOCK_ENV, str(tmp_path / "izo-polza-private.sock"))
    with pytest.raises(ValueError, match="POLZA_PRIVATE_TRANSPORT_UNAVAILABLE"):
        private_transport_from_env()


def test_configured_path_builds_uds_transport(monkeypatch, sock_env):
    calls: list[dict] = []
    sentinel = object()

    def recorder(*args, **kwargs):
        calls.append(kwargs)
        return sentinel

    monkeypatch.setattr(polza.httpx, "AsyncHTTPTransport", recorder)
    transport = private_transport_from_env()
    assert transport is sentinel
    assert calls == [{"uds": sock_env}]


def test_fixed_method_path_and_headers_through_private_transport(monkeypatch, sock_env):
    recorder = RecordingTransport(payload=CATALOG_PAYLOAD)
    monkeypatch.setattr(polza.httpx, "AsyncHTTPTransport", lambda **kwargs: recorder)
    rows = asyncio.run(fetch_polza_models(api_key=FAKE_KEY))
    assert rows[0]["id"] == "polza:" + PINNED_MODEL
    request = recorder.requests[0]
    assert request.method == "GET"
    assert str(request.url) == "http://polza-relay.invalid/api/v1/models"
    assert request.headers["accept-encoding"] == "identity"
    assert request.headers["authorization"] == "Bearer " + FAKE_KEY


def test_chat_completion_stays_fixed_single_shot(monkeypatch, sock_env):
    recorder = RecordingTransport(payload={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})
    monkeypatch.setattr(polza.httpx, "AsyncHTTPTransport", lambda **kwargs: recorder)
    payload = asyncio.run(request_polza_chat_completion(
        api_key=FAKE_KEY, model_id=PINNED_MODEL, messages=[{"role": "user", "content": "hi"}],
        max_tokens=MAX_TOKENS_VALUE,
    ))
    assert payload["choices"][0]["message"]["content"] == "ok"
    request = recorder.requests[0]
    assert request.method == "POST"
    assert str(request.url) == "http://polza-relay.invalid/api/v1/chat/completions"
    body = json.loads(request.content)
    assert body == {"model": PINNED_MODEL, "messages": [{"role": "user", "content": "hi"}], "stream": False, "max_tokens": MAX_TOKENS_VALUE}


def test_connection_failure_fails_closed_without_second_attempt(monkeypatch, sock_env):
    recorder = RecordingTransport(fail=httpx.ConnectError("private socket refused"))
    monkeypatch.setattr(polza.httpx, "AsyncHTTPTransport", lambda **kwargs: recorder)
    with pytest.raises(PolzaTransportError) as excinfo:
        asyncio.run(fetch_polza_models(api_key=FAKE_KEY))
    assert excinfo.value.code == "POLZA_CONNECTION_FAILED"
    assert len(recorder.requests) == 1


def test_api_key_is_never_echoed_in_errors(monkeypatch, sock_env):
    recorder = RecordingTransport(status=401, payload={"error": {"message": "bad key " + FAKE_KEY}})
    monkeypatch.setattr(polza.httpx, "AsyncHTTPTransport", lambda **kwargs: recorder)
    with pytest.raises(PolzaTransportError) as excinfo:
        asyncio.run(fetch_polza_models(api_key=FAKE_KEY))
    assert excinfo.value.code == "POLZA_HTTP_ERROR"
    assert FAKE_KEY not in str(excinfo.value)
    assert FAKE_KEY not in repr(excinfo.value)


def test_status_semantics_stay_bounded(monkeypatch, sock_env):
    recorder = RecordingTransport(status=500, payload={"error": {"code": "RATE_LIMITED"}})
    monkeypatch.setattr(polza.httpx, "AsyncHTTPTransport", lambda **kwargs: recorder)
    with pytest.raises(PolzaTransportError) as excinfo:
        asyncio.run(fetch_polza_models(api_key=FAKE_KEY))
    assert excinfo.value.code == "POLZA_RATE_LIMITED"
    assert excinfo.value.status_code == 500


def test_oversized_body_stays_bounded_over_private_transport(monkeypatch, sock_env):
    recorder = RecordingTransport(raw=b"x" * (4 * 1024 * 1024 + 1))
    monkeypatch.setattr(polza.httpx, "AsyncHTTPTransport", lambda **kwargs: recorder)
    with pytest.raises(PolzaTransportError) as excinfo:
        asyncio.run(fetch_polza_models(api_key=FAKE_KEY))
    assert excinfo.value.code == "POLZA_RESPONSE_TOO_LARGE"


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="AF_UNIX unavailable on this host")
def test_live_mock_unix_socket_server_serves_the_fixed_path(tmp_path, monkeypatch):
    sock_path = str(tmp_path / "polza-live.sock")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(sock_path)
    server.listen(1)
    seen: list[bytes] = []

    def serve() -> None:
        conn, _ = server.accept()
        with conn:
            seen.append(conn.recv(65536))
            body = json.dumps(CATALOG_PAYLOAD).encode("utf-8")
            conn.sendall(
                b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: "
                + str(len(body)).encode("utf-8") + b"\r\n\r\n" + body
            )

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    monkeypatch.setenv(POLZA_PRIVATE_SOCK_ENV, sock_path)
    try:
        rows = asyncio.run(fetch_polza_models(api_key=FAKE_KEY))
    finally:
        thread.join(timeout=10)
        server.close()
    assert rows[0]["id"] == "polza:" + PINNED_MODEL
    assert seen and seen[0].startswith(b"GET /api/v1/models HTTP/1.1")
    assert b"Host: polza-relay.invalid\r\n" in seen[0]
    assert FAKE_KEY.encode("utf-8") in seen[0]