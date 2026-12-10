"""Contract checks for the separate bounded Polza chat relay; no real traffic.

Every case uses an in-process fake upstream or an in-memory HTTP handler:
no Docker, no real network, no real key, no real Polza traffic. The
accepted read-only relay (polza_readonly_relay.py) must stay
byte-identical, and this relay must stay a separate serialized server
that only speaks the accepted client contract (POLZA-PRIVATE-TRANSPORT-001).
"""
import asyncio
import hashlib
import importlib.util
import io
import json
import re
import socket
import socketserver
import ssl
import time
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from app.integrations.polza import extract_polza_actual_cost_rub, request_polza_chat_completion

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "polza_chat_relay", ROOT / "ops/docker/dev/polza_chat_relay.py"
)
relay = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(relay)

AUTH = "Bearer pza_synthetic_chat_relay_value"
PINNED = "openai/gpt-4o"
HOST_HEADER = "Host: polza-relay.invalid"
ERROR_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
READONLY_SHA256 = "58B9949F8BF78E37CAE812D6937974A0202238B7FB919349E1237BC3A9E02771"
MAX_TOKENS = 512  # documented Polza output cap: polza-ai/docs gaidy/chat-completions.mdx


def body_for(model=PINNED, messages=None, stream=False, max_tokens=MAX_TOKENS, **extra):
    payload = {"model": model, "messages": [{"role": "user", "content": "hi"}] if messages is None else messages, "stream": stream, "max_tokens": max_tokens}
    payload.update(extra)
    return json.dumps(payload).encode("utf-8")


def body_without_max_tokens():
    """The exact valid shape minus max_tokens: missing must never default."""
    return json.dumps({"model": PINNED, "messages": [{"role": "user", "content": "hi"}], "stream": False}).encode("utf-8")


class Response:
    def __init__(self, status, content=b"", media="application/json", encoding=None):
        self.status, self.content, self.media, self.encoding = status, content, media, encoding

    def getheader(self, header, default):
        if header == "Content-Type":
            return self.media
        if header == "Content-Encoding":
            return self.encoding or ""
        return default

    def read(self, length):
        return self.content[:length]


class FakeConnection:
    """Records construction and one request; replies with a canned response."""

    instances: list["FakeConnection"] = []

    def __init__(self, host, port, context, timeout, response=None, fail=None):
        assert host == "polza.ai" and port == 443
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        assert 0 < timeout <= relay.CONNECT_TIMEOUT_SECONDS
        self.calls = []
        self.fail = fail
        self.response = response or Response(200, b'{"ok":true}')
        self.sock = None
        self.closed = False
        FakeConnection.instances.append(self)

    def request(self, method, path, body=None, headers=None):
        self.calls.append((method, path, body, headers))

    def getresponse(self):
        if self.fail is not None:
            raise self.fail
        return self.response

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def fresh_connections():
    FakeConnection.instances = []
    yield


@pytest.fixture(autouse=True)
def deployed_allowlist(monkeypatch):
    # A configured owner/admin deployment allowlist, as main() reads it once
    # at start; individual tests override it to prove the fail-closed cases.
    monkeypatch.setattr(relay, "CHAT_MODEL_ALLOWLIST", frozenset({PINNED}))


def install(monkeypatch, **kwargs):
    def factory(*args, **init):
        return FakeConnection(*args, response=kwargs.get("response"), fail=kwargs.get("fail"), **init)

    monkeypatch.setattr(relay.http.client, "HTTPSConnection", factory)


def past_deadline():
    return time.monotonic() - 1.0


def test_contract_constants_and_separation_from_readonly_relay():
    assert relay.SOCKET.as_posix() == "/run/izo-polza-chat/polza-chat.sock"
    assert relay.EXPECTED_HOST == "polza-relay.invalid"
    assert (relay.MODELS_PATH, relay.CHAT_PATH) == ("/api/v1/models", "/api/v1/chat/completions")
    # The chat permission comes only from the bounded deployment allowlist.
    assert relay.ALLOWLIST_ENV == "POLZA_CHAT_RELAY_MODELS"
    assert relay.MAX_ALLOWLIST_MODELS == 16
    assert relay.DIR_UID != 10005 and (relay.DIR_GID, relay.DIR_MODE) == (10001, 0o750)
    assert 0 < relay.MODELS_DEADLINE_SECONDS <= 30 and 0 < relay.CHAT_DEADLINE_SECONDS <= 120
    assert 0 < relay.MAX_REQUEST_BYTES <= 256 * 1024 and relay.MAX_RESPONSE_BYTES == 4 * 1024 * 1024
    expected_base = socketserver.UnixStreamServer if hasattr(socketserver, "UnixStreamServer") else socketserver.TCPServer
    assert issubclass(relay.Server, expected_base)  # serialized, one connection at a time


def test_readonly_relay_stays_byte_identical():
    digest = hashlib.sha256((ROOT / "ops/docker/dev/polza_readonly_relay.py").read_bytes()).hexdigest().upper()
    assert digest == READONLY_SHA256


def test_allowlist_is_bounded_strict_and_fails_closed():
    # Unset allowlist: no chat permission at all, and no implicit default.
    assert relay.parse_model_allowlist(None) == frozenset()
    assert relay.parse_model_allowlist("openai/gpt-4o") == frozenset({"openai/gpt-4o"})
    exact = ",".join(f"vendor/model{i}" for i in range(relay.MAX_ALLOWLIST_MODELS))
    assert len(relay.parse_model_allowlist(exact)) == relay.MAX_ALLOWLIST_MODELS
    for invalid in [
        "", " ", "*", "openai/*", "*/gpt-4o", "no-slash", "openai/", "/gpt-4o",
        "openai//x", "vendor/model with space", "vendor/ok,*", "..", "a" * 65 + "/ok",
    ]:
        with pytest.raises(ValueError):
            relay.parse_model_allowlist(invalid)
    with pytest.raises(ValueError):  # duplicates fail closed
        relay.parse_model_allowlist("openai/gpt-4o,openai/gpt-4o")
    with pytest.raises(ValueError):  # more than the fixed small maximum
        relay.parse_model_allowlist(",".join(f"vendor/model{i}" for i in range(relay.MAX_ALLOWLIST_MODELS + 1)))


def test_post_rejects_unlisted_model_without_upstream_request(monkeypatch):
    monkeypatch.setattr(relay, "CHAT_MODEL_ALLOWLIST", frozenset())  # allowlist absent
    response, requests = run_handler(post_packet(body_for(), f"{HOST_HEADER}\r\nAuthorization: {AUTH}"), monkeypatch)
    assert int(response.split(b" ", 2)[1]) == 400
    assert requests == []  # a rejected model never reaches the upstream
    assert json.loads(response.split(b"\r\n\r\n", 1)[1]) == {"error": {"code": "RELAY_MODEL_UNKNOWN"}}


def test_catalog_works_without_allowlist_and_grants_no_post_permission(monkeypatch):
    monkeypatch.setattr(relay, "CHAT_MODEL_ALLOWLIST", frozenset())
    get_packet = f"GET /api/v1/models HTTP/1.1\r\n{HOST_HEADER}\r\nAuthorization: {AUTH}\r\n\r\n".encode()
    response, requests = run_handler(get_packet, monkeypatch)
    assert int(response.split(b" ", 2)[1]) == 200  # catalog GET stays available
    assert requests == [("GET", relay.MODELS_PATH, AUTH, None)]
    # A catalog row/price (any model the vendor lists) grants no POST permission.
    response, requests = run_handler(post_packet(body_for("anthropic/claude-sonnet-4.6"), f"{HOST_HEADER}\r\nAuthorization: {AUTH}"), monkeypatch)
    assert int(response.split(b" ", 2)[1]) == 400
    assert requests == []


def test_multiple_listed_exact_members_allowed_unlisted_rejected(monkeypatch):
    monkeypatch.setattr(relay, "CHAT_MODEL_ALLOWLIST", frozenset({"openai/gpt-4o", "anthropic/claude-sonnet-4.6"}))
    headers = f"{HOST_HEADER}\r\nAuthorization: {AUTH}"
    for listed in ("openai/gpt-4o", "anthropic/claude-sonnet-4.6"):
        response, requests = run_handler(post_packet(body_for(model=listed), headers), monkeypatch)
        assert int(response.split(b" ", 2)[1]) == 200 and len(requests) == 1
    response, requests = run_handler(post_packet(body_for(model="openai/other-model"), headers), monkeypatch)
    assert int(response.split(b" ", 2)[1]) == 400 and requests == []


@pytest.mark.parametrize(("response", "expected"), [
    (Response(200, b'{"data":[]}'), (200, b'{"data":[]}')),
    (Response(401, b"private upstream detail"), (401, relay.error("RELAY_UPSTREAM_UNAUTHORIZED"))),
    (Response(403, b"private"), (403, relay.error("RELAY_UPSTREAM_FORBIDDEN"))),
    (Response(429, b"slow down"), (429, relay.error("RELAY_UPSTREAM_RATE_LIMITED"))),
    (Response(302, b"redirect target"), (502, relay.error("RELAY_UPSTREAM_ERROR"))),
    (Response(500, b"boom"), (502, relay.error("RELAY_UPSTREAM_ERROR"))),
    (Response(200, b"<html>", "text/html"), (502, relay.error("RELAY_UPSTREAM_ERROR"))),
    (Response(200, b"gz", encoding="gzip"), (502, relay.error("RELAY_UPSTREAM_ERROR"))),
    (Response(200, b"x" * (relay.MAX_RESPONSE_BYTES + 1)), (502, relay.error("RELAY_UPSTREAM_ERROR"))),
])
def test_forward_is_single_attempt_fixed_origin_and_sanitized(monkeypatch, response, expected):
    install(monkeypatch, response=response)
    status, data = relay.forward("GET", relay.MODELS_PATH, AUTH, None, time.monotonic() + 20)
    assert (status, data) == expected
    assert len(FakeConnection.instances) == 1  # never retried
    conn = FakeConnection.instances[0]
    assert conn.closed and conn.calls == [("GET", relay.MODELS_PATH, None, {
        "Accept": "application/json", "Accept-Encoding": "identity", "Authorization": AUTH,
    })]
    if status != 200:
        assert b"private" not in data and b"boom" not in data and b"redirect" not in data
        assert AUTH.encode() not in data


def test_upstream_chat_post_declares_content_type_json(monkeypatch):
    install(monkeypatch)
    body = body_for()
    status, _ = relay.forward("POST", relay.CHAT_PATH, AUTH, body, time.monotonic() + 20)
    assert status == 200 and len(FakeConnection.instances) == 1
    connection = FakeConnection.instances[0]
    assert connection.closed and connection.calls == [("POST", relay.CHAT_PATH, body, {
        "Accept": "application/json", "Accept-Encoding": "identity", "Authorization": AUTH,
        "Content-Type": "application/json",
    })]


@pytest.mark.parametrize("response", [None])
def test_forward_timeout_and_transport_failure_stay_bounded(monkeypatch, response):
    install(monkeypatch, fail=TimeoutError("upstream deadline"))
    with pytest.raises(TimeoutError):
        relay.forward("GET", relay.MODELS_PATH, AUTH, None, time.monotonic() + 20)
    install(monkeypatch, fail=OSError("reset"))
    with pytest.raises(OSError):
        relay.forward("GET", relay.MODELS_PATH, AUTH, None, time.monotonic() + 20)
    assert all(conn.closed for conn in FakeConnection.instances)


def test_forward_expired_deadline_refuses_before_connecting(monkeypatch):
    install(monkeypatch)
    with pytest.raises(TimeoutError):
        relay.forward("POST", relay.CHAT_PATH, AUTH, body_for(), past_deadline())
    assert FakeConnection.instances == []  # absolute deadline, no connection attempt


def test_forward_refuses_unapproved_requests(monkeypatch):
    install(monkeypatch)
    with pytest.raises(ValueError):
        relay.forward("GET", "/api/v1/key", AUTH, None, time.monotonic() + 20)
    with pytest.raises(ValueError):
        relay.forward("GET", "https://example.invalid/api/v1/models", AUTH, None, time.monotonic() + 20)
    with pytest.raises(ValueError):
        relay.forward("POST", relay.CHAT_PATH, "Bearer invalid", None, time.monotonic() + 20)
    assert FakeConnection.instances == []


@pytest.mark.parametrize("raw", [
    b"not json",
    b"[1,2]",
    b'{"model":"a/b","messages":[{"role":"user","content":"x"}],"stream":false,"max_tokens":1,"model":"a/b"}',
    body_for(stream=True),
    body_for(stream=0),
    body_for(model="openai/unknown-model"),
    body_for(model="https://example.invalid/x"),
    body_for(messages=[]),
    body_for(messages={"role": "user", "content": "hi"}),
    body_for(messages=[{"role": "tool", "content": "hi"}]),
    body_for(messages=[{"role": "user", "content": "hi", "name": "x"}]),
    body_for(messages=[{"role": "user", "content": 5}]),
    body_for(temperature=0.5),
    body_for(messages=[{"role": "user", "content": "x" * 20_000}]),
    b'{"model":',
    b"\xff\xfe",
])
def test_chat_body_rejects_everything_but_the_supported_shape(raw):
    with pytest.raises(relay.ChatBodyError):
        relay.parse_chat_body(raw)


@pytest.mark.parametrize("raw", [
    body_without_max_tokens(),  # missing: never defaulted, never dispatched
    body_for(max_tokens=True),
    body_for(max_tokens=False),
    body_for(max_tokens=0),
    body_for(max_tokens=-1),
    body_for(max_tokens=relay.MAX_MAX_TOKENS + 1),
    body_for(max_tokens=1.0),
    body_for(max_tokens="512"),
    body_for(max_tokens=None),
])
def test_chat_body_requires_an_explicit_integer_max_tokens_within_bounds(raw):
    with pytest.raises(relay.ChatBodyError) as excinfo:
        relay.parse_chat_body(raw)
    # A missing field fails the exact-shape check; every present-but-invalid
    # value (bool, out-of-bounds, non-integer) gets its own bounded code.
    expected = "RELAY_BODY_INVALID" if b"max_tokens" not in raw else "RELAY_MAX_TOKENS_INVALID"
    assert (excinfo.value.code, excinfo.value.status) == (expected, 400)


def test_chat_body_accepts_only_the_exact_client_shape():
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "there"},
    ]
    assert relay.parse_chat_body(body_for(messages=messages))["model"] == PINNED
    assert relay.parse_chat_body(body_for(messages=[{"role": "user", "content": ""}])) is not None
    assert relay.parse_chat_body(body_for(max_tokens=1))["max_tokens"] == 1  # inclusive lower bound
    assert relay.parse_chat_body(body_for(max_tokens=relay.MAX_MAX_TOKENS))["max_tokens"] == 512


def run_handler(packet, monkeypatch, synthetic=None):
    requests = []

    def recording(method, path, auth, body, deadline):
        if synthetic is not None:
            return synthetic(method, path, auth, body, deadline)
        requests.append((method, path, auth, body))
        return 200, b'{"ok":true}'

    monkeypatch.setattr(relay, "forward", recording)
    output = io.BytesIO()

    class MemoryHandler(relay.Handler):
        def setup(self):
            self.rfile = io.BytesIO(packet)
            self.wfile = output

        def finish(self):
            return

    MemoryHandler(None, None, None)
    return output.getvalue(), requests


def post_packet(body: bytes, headers: str) -> bytes:
    return (
        f"POST /api/v1/chat/completions HTTP/1.1\r\n{headers}\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode() + body


@pytest.mark.parametrize(("packet", "expected_status", "forwarded"), [
    (f"GET /api/v1/models HTTP/1.1\r\n{HOST_HEADER}\r\nAuthorization: {AUTH}\r\n\r\n".encode(), 200, 1),
    (b"GET /api/v1/models HTTP/1.1\r\nAuthorization: " + AUTH.encode() + b"\r\n\r\n", 400, 0),  # wrong/absent Host
    (f"GET /api/v1/models HTTP/1.1\r\nHost: example.invalid\r\nAuthorization: {AUTH}\r\n\r\n".encode(), 400, 0),
    (f"GET /healthz HTTP/1.1\r\n{HOST_HEADER}\r\nAuthorization: {AUTH}\r\n\r\n".encode(), 403, 0),
    (f"GET /api/v1/key HTTP/1.1\r\n{HOST_HEADER}\r\nAuthorization: {AUTH}\r\n\r\n".encode(), 403, 0),
    (b"GET https://example.invalid/api/v1/models HTTP/1.1\r\n" + HOST_HEADER.encode() + f"\r\nAuthorization: {AUTH}\r\n\r\n".encode(), 403, 0),
    (f"GET /api/v1/models HTTP/1.1\r\n{HOST_HEADER}\r\nAuthorization: {AUTH}\r\nAuthorization: {AUTH}\r\n\r\n".encode(), 401, 0),
    (f"GET /api/v1/models HTTP/1.1\r\n{HOST_HEADER}\r\nAuthorization: Bearer wrong\r\n\r\n".encode(), 401, 0),
    (f"GET /api/v1/models HTTP/1.1\r\n{HOST_HEADER}\r\nTransfer-Encoding: chunked\r\nAuthorization: {AUTH}\r\n\r\n".encode(), 400, 0),
    (post_packet(body_for(), f"{HOST_HEADER}\r\nAuthorization: {AUTH}"), 200, 1),
    (post_packet(body_for(stream=True), f"{HOST_HEADER}\r\nAuthorization: {AUTH}"), 400, 0),
    (post_packet(body_for(model="openai/unknown-model"), f"{HOST_HEADER}\r\nAuthorization: {AUTH}"), 400, 0),
    (post_packet(body_for(temperature=0.5), f"{HOST_HEADER}\r\nAuthorization: {AUTH}"), 400, 0),
    (post_packet(body_without_max_tokens(), f"{HOST_HEADER}\r\nAuthorization: {AUTH}"), 400, 0),  # missing cap
    (post_packet(body_for(max_tokens=True), f"{HOST_HEADER}\r\nAuthorization: {AUTH}"), 400, 0),  # bool cap
    (post_packet(body_for(max_tokens=relay.MAX_MAX_TOKENS + 1), f"{HOST_HEADER}\r\nAuthorization: {AUTH}"), 400, 0),  # over cap
    (post_packet(b"{bad json", f"{HOST_HEADER}\r\nAuthorization: {AUTH}"), 400, 0),
    (post_packet(body_for()[:-1] + b',"stream":false}', f"{HOST_HEADER}\r\nAuthorization: {AUTH}"), 400, 0),  # duplicate key
    (f"POST /api/v1/chat/completions HTTP/1.1\r\n{HOST_HEADER}\r\nTransfer-Encoding: chunked\r\nAuthorization: {AUTH}\r\n\r\n".encode(), 400, 0),
    (f"POST /api/v1/chat/completions HTTP/1.1\r\n{HOST_HEADER}\r\nContent-Length: {relay.MAX_REQUEST_BYTES + 1}\r\nAuthorization: {AUTH}\r\n\r\n".encode(), 413, 0),
    (post_packet(body_for(), HOST_HEADER), 401, 0),  # no auth
    (b"CONNECT example.invalid:443 HTTP/1.1\r\n" + HOST_HEADER.encode() + b"\r\n\r\n", 403, 0),
    (f"PUT /api/v1/chat/completions HTTP/1.1\r\n{HOST_HEADER}\r\nAuthorization: {AUTH}\r\n\r\n".encode(), 403, 0),
])
def test_request_policy_is_exact_and_bounded(monkeypatch, packet, expected_status, forwarded):
    response, requests = run_handler(packet, monkeypatch)
    assert int(response.split(b" ", 2)[1]) == expected_status
    assert len(requests) == forwarded
    assert b"Cache-Control: no-store" in response
    assert b"pza_" not in response  # the API key is never echoed
    if response.count(b"\r\n\r\n") and not response.endswith(b'{"ok":true}'):
        code = json.loads(response.split(b"\r\n\r\n", 1)[1])["error"]["code"]
        assert ERROR_CODE.fullmatch(code)


def test_post_forwards_the_exact_client_body_once(monkeypatch):
    body = body_for()
    packet = (
        "POST /api/v1/chat/completions HTTP/1.1\r\n"
        f"{HOST_HEADER}\r\nAccept-Encoding: identity\r\nAccept: application/json\r\n"
        f"Authorization: {AUTH}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
    ).encode() + body
    response, requests = run_handler(packet, monkeypatch)
    assert int(response.split(b" ", 2)[1]) == 200
    assert requests == [("POST", relay.CHAT_PATH, AUTH, body)]
    # max_tokens travels byte-exact inside the bounded POST payload only.
    assert json.loads(body)["max_tokens"] == MAX_TOKENS


@pytest.mark.parametrize("cap", [relay.MIN_MAX_TOKENS, 7, relay.MAX_MAX_TOKENS])
def test_max_tokens_is_forwarded_byte_exact_once(monkeypatch, cap):
    body = body_for(max_tokens=cap)
    packet = post_packet(body, f"{HOST_HEADER}\r\nAuthorization: {AUTH}")
    response, requests = run_handler(packet, monkeypatch)
    assert int(response.split(b" ", 2)[1]) == 200
    assert requests == [("POST", relay.CHAT_PATH, AUTH, body)]


def test_upstream_timeout_maps_to_bounded_sanitized_error(monkeypatch):
    def slow(*args):
        raise TimeoutError("upstream deadline")

    packet = f"GET /api/v1/models HTTP/1.1\r\n{HOST_HEADER}\r\nAuthorization: {AUTH}\r\n\r\n".encode()
    response, _ = run_handler(packet, monkeypatch, synthetic=slow)
    assert int(response.split(b" ", 2)[1]) == 504
    assert b"pza_" not in response
    assert json.loads(response.split(b"\r\n\r\n", 1)[1]) == {"error": {"code": "RELAY_TIMEOUT"}}


def test_real_client_through_relay_preserves_exact_payload_and_actual_rub(monkeypatch, tmp_path):
    monkeypatch.setattr(socket, 'AF_UNIX', getattr(socket, 'AF_UNIX', object()), raising=False)
    monkeypatch.setenv("POLZA_PRIVATE_SOCK_PATH", str(tmp_path / "chat.sock"))
    messages = [{"role": "user", "content": "Test message"}]
    expected = {"model": PINNED, "messages": messages, "stream": False, "max_tokens": 127}
    outbound = []

    def synthetic(method, path, auth, body, deadline):
        outbound.append((method, path, auth, body))
        return 200, b'{"choices":[{"message":{"content":"OK"}}],"usage":{"cost_rub":"0.025"}}'

    def exchange(req):
        req.read()
        assert req.extensions["timeout"] and req.url.scheme == "http" and req.url.host == "polza-relay.invalid"
        headers = b"".join(k + b": " + v + b"\r\n" for k, v in req.headers.raw)
        incoming = req.method.encode() + b" " + req.url.raw_path + b" HTTP/1.1\r\n" + headers + b"\r\n" + req.content
        response, _ = run_handler(incoming, monkeypatch, synthetic)
        status = int(response.split(b" ", 2)[1])
        assert json.loads(req.content) == expected
        assert outbound == [("POST", relay.CHAT_PATH, AUTH, req.content)]
        return httpx.Response(status, content=response.split(b"\r\n\r\n", 1)[1])

    result = asyncio.run(request_polza_chat_completion(
        api_key=AUTH.split(" ", 1)[1], model_id="polza:" + PINNED, messages=messages,
        max_tokens=127, transport=httpx.MockTransport(exchange),
    ))
    assert extract_polza_actual_cost_rub(result) == Decimal("0.025")
