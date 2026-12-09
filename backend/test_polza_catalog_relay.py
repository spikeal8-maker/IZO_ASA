"""POLZA-CATALOG-RELAY-001: the catalog-only relay wire contract.

No real network anywhere: the fake upstream is an in-process fake
HTTPSConnection, and the targeted real-socket fixture drives the actual
AF_UNIX server with a raw Unix-socket client (skipped where AF_UNIX is
unavailable; it executes for real inside the Linux dev image). The tests
prove the relay serves exactly one anonymous credential-free GET, denies
every other method/path/query, never accepts or forwards an Authorization,
never follows redirects, bounds bodies and timeouts, and sanitizes
failures. The accepted read-only and chat relays must stay byte-identical.
The app-side no-TCP-fallback and last-good-preservation guarantees live in
POLZA-READONLY-PRICING-CATALOG-001 (test_polza_readonly_catalog.py and
test_polza_catalog_socket_e2e.py) and are not re-proven here.
"""
import hashlib
import http.client
import importlib.util
import io
import json
import socket
import ssl
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "polza_catalog_relay", ROOT / "ops/docker/dev/polza_catalog_relay.py"
)
relay = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(relay)

READONLY_SHA256 = "58B9949F8BF78E37CAE812D6937974A0202238B7FB919349E1237BC3A9E02771"
CHAT_SHA256 = "77259192629E259A9A73E51C1A62CFCDABA483A7A31D3A3E317923EA4410240F"
HOST_HEADER = "Host: polza-relay.invalid"
CATALOG = json.dumps({"data": [{"id": "synth/model-0", "top_provider": {"pricing": {
    "currency": "RUB", "prompt_per_million": "7.5", "completion_per_million": "22.5"}}}]}).encode()


def test_existing_relays_stay_byte_identical():
    # The catalog relay must never open or join the authenticated routes.
    digest = lambda name: hashlib.sha256((ROOT / "ops/docker/dev" / name).read_bytes()).hexdigest().upper()
    assert digest("polza_readonly_relay.py") == READONLY_SHA256
    assert digest("polza_chat_relay.py") == CHAT_SHA256


def test_compose_is_profiled_and_has_no_public_port():
    text = (ROOT / "ops/docker/dev/compose.polza-catalog.yml").read_text(encoding="utf-8")
    assert "profiles:" in text and "polza-catalog" in text  # off by default
    assert "ports:" not in text  # no public port, ever
    assert "pull_policy: never" in text and "cap_drop: [ALL]" in text


# --- fake upstream (in-process; never the real network) ------------------------


class FakeResponse:
    def __init__(self, status=200, media="application/json", data=b"{}", headers=None):
        self.status = status
        self.media = media
        self.data = data
        self.headers = headers or {}

    def getheader(self, name, default=None):
        if name == "Content-Type":
            return self.media
        return self.headers.get(name, default)

    def read(self, size=-1):
        return self.data if size is None or size < 0 else self.data[:size]


@pytest.fixture
def upstream(monkeypatch):
    """Record every upstream attempt; serve a canned response or error."""
    state = SimpleNamespace(instances=[], response=FakeResponse(data=CATALOG), error=None)

    class FakeHTTPSConnection:
        def __init__(self, host, port, *, context=None, timeout=None):
            self.host, self.port, self.context, self.timeout = host, port, context, timeout
            self.sock = None
            self.calls = []
            state.instances.append(self)

        def request(self, method, path, body=None, headers=None):
            self.calls.append((method, path, dict(headers or {})))
            if state.error is not None:
                raise state.error

        def getresponse(self):
            return state.response

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", FakeHTTPSConnection)
    return state


def run_handler(packet: bytes) -> bytes:
    """Drive the real handler in memory; return the raw response bytes."""
    output = io.BytesIO()

    class MemoryHandler(relay.Handler):
        def setup(self):
            self.rfile = io.BytesIO(packet)
            self.wfile = output

        def finish(self):
            return

    MemoryHandler(None, None, None)
    return output.getvalue()


def status_of(response: bytes) -> str:
    return response.split(b" ", 2)[1].decode()


def body_of(response: bytes) -> bytes:
    return response.split(b"\r\n\r\n", 1)[1]


def get_packet(path="/api/v1/models", extra=(), method="GET", host="polza-relay.invalid"):
    lines = [f"{method} {path} HTTP/1.1", f"Host: {host}", *extra, "", ""]
    return "\r\n".join(lines).encode()


# --- the one allowed anonymous GET ----------------------------------------------


def test_catalog_get_is_anonymous_fixed_origin_and_minimal(upstream):
    response = run_handler(get_packet())
    assert status_of(response) == "200" and body_of(response) == CATALOG
    assert len(upstream.instances) == 1
    conn = upstream.instances[0]
    assert (conn.host, conn.port) == ("polza.ai", 443)
    # Default TLS validation, never a custom or disabled context.
    assert isinstance(conn.context, ssl.SSLContext)
    assert conn.context.verify_mode == ssl.CERT_REQUIRED and conn.context.check_hostname
    assert conn.calls == [("GET", "/api/v1/models", {
        "Accept": "application/json", "Accept-Encoding": "identity"})]


def test_authorization_is_refused_and_never_reaches_upstream(upstream):
    for header in ["Authorization: Bearer pza_synthetic", "Authorization: Basic dXNlcjpwYXNz"]:
        response = run_handler(get_packet(extra=[header]))
        assert status_of(response) == "401"
        assert json.loads(body_of(response)) == {"error": {"code": "RELAY_UNAUTHORIZED"}}
    assert upstream.instances == []  # zero upstream contact with any credential
    # Even the liveness probe refuses a credential instead of ignoring it.
    assert status_of(run_handler(get_packet(path="/healthz", extra=["Authorization: Bearer x"]))) == "401"


# --- everything else is denied ---------------------------------------------------


@pytest.mark.parametrize("packet", [
    get_packet(path="/api/v1/key"),                                   # sibling authenticated route
    get_packet(path="/api/v2/balance"),
    get_packet(path="/api/v1/models?cursor=1"),                       # any query string
    get_packet(path="/api/v1/models/extra"),
    get_packet(method="POST", extra=["Content-Length: 0"]),
    get_packet(method="PUT"),
    get_packet(method="DELETE"),
    get_packet(method="HEAD"),
])
def test_wrong_requests_are_denied_without_upstream(packet, upstream):
    assert status_of(run_handler(packet)) == "403"
    assert upstream.instances == []


@pytest.mark.parametrize("packet", [
    get_packet(extra=["Transfer-Encoding: chunked"]),
    get_packet(extra=["Content-Length: 5"]),
])
def test_request_bodies_are_rejected(packet, upstream):
    assert status_of(run_handler(packet)) == "400"
    assert upstream.instances == []


def test_wrong_or_missing_host_is_denied(upstream):
    assert status_of(run_handler(get_packet(host="polza.ai"))) == "400"
    assert status_of(run_handler(get_packet(host="evil.example"))) == "400"
    lines = [b"GET /api/v1/models HTTP/1.0", b"", b""]
    assert status_of(run_handler(b"\r\n".join(lines))) == "400"  # no Host at all
    assert upstream.instances == []


def test_healthz_answers_without_host_or_upstream(upstream):
    response = run_handler(b"GET /healthz HTTP/1.0\r\n\r\n")
    assert status_of(response) == "200" and json.loads(body_of(response)) == {"ok": True}
    assert upstream.instances == []


# --- bounded, sanitized upstream failures ----------------------------------------


def test_redirects_are_never_followed_or_echoed(upstream):
    upstream.response = FakeResponse(status=302, headers={"Location": "https://elsewhere.invalid/steal"})
    response = run_handler(get_packet())
    assert status_of(response) == "502"
    assert json.loads(body_of(response)) == {"error": {"code": "RELAY_UPSTREAM_ERROR"}}
    assert b"elsewhere" not in response and b"Location" not in response
    assert len(upstream.instances) == 1  # exactly one attempt, never followed


def test_oversized_upstream_body_fails_closed(upstream):
    upstream.response = FakeResponse(data=b"x" * (relay.MAX_RESPONSE_BYTES + 5))
    assert status_of(run_handler(get_packet())) == "502"


@pytest.mark.parametrize("response", [
    FakeResponse(status=429),
    FakeResponse(status=500),
    FakeResponse(media="text/html"),
])
def test_non_200_or_non_json_upstream_is_one_sanitized_code(response, upstream):
    upstream.response = response
    result = run_handler(get_packet())
    assert status_of(result) == "502"
    assert json.loads(body_of(result)) == {"error": {"code": "RELAY_UPSTREAM_ERROR"}}


def test_relay_bounds_transport_not_schema(upstream):
    # A 200 JSON-typed body is passed through byte-exact; malformed schemas
    # fail closed on the consumer side (POLZA-READONLY-PRICING-CATALOG-001),
    # never by rewriting or guessing inside the relay.
    upstream.response = FakeResponse(data=b"not json at all")
    result = run_handler(get_packet())
    assert status_of(result) == "200" and body_of(result) == b"not json at all"


def test_upstream_timeout_is_bounded_and_sanitized(upstream):
    upstream.error = TimeoutError("slow vendor")
    result = run_handler(get_packet())
    assert status_of(result) == "504"
    assert json.loads(body_of(result)) == {"error": {"code": "RELAY_TIMEOUT"}}


def test_upstream_reset_is_bounded_and_sanitized(upstream):
    upstream.error = ConnectionResetError("reset")
    result = run_handler(get_packet())
    assert status_of(result) == "502"
    assert json.loads(body_of(result)) == {"error": {"code": "RELAY_UPSTREAM_ERROR"}}


# --- targeted real-socket fixture (AF_UNIX; skipped on hosts without it) --------

requires_af_unix = pytest.mark.skipif(
    not hasattr(socket, "AF_UNIX"), reason="AF_UNIX unavailable on this host (runs in the Linux dev image)"
)


def unix_request(sock_path: str, request_line: str, headers=()) -> str:
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(5)
        client.connect(sock_path)
        client.sendall(("\r\n".join([request_line, *headers, "", ""]) + "\r\n").encode())
        chunks = []
        while True:
            data = client.recv(65536)
            if not data:
                break
            chunks.append(data)
    return b"".join(chunks).decode("latin-1")


@requires_af_unix
def test_real_socket_serves_only_the_anonymous_catalog_get(tmp_path, upstream):
    sock_path = str(tmp_path / "catalog.sock")
    server = relay.Server(sock_path, relay.Handler)
    assert server.socket.family == socket.AF_UNIX  # Unix only: no TCP listener exists
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        ok = unix_request(sock_path, "GET /api/v1/models HTTP/1.0", [HOST_HEADER])
        assert ok.startswith("HTTP/1.0 200") and CATALOG.decode() in ok
        denied = unix_request(sock_path, "GET /api/v1/models HTTP/1.0",
                              [HOST_HEADER, "Authorization: Bearer pza_synthetic"])
        assert denied.startswith("HTTP/1.0 401")
        wrong_path = unix_request(sock_path, "GET /api/v1/key HTTP/1.0", [HOST_HEADER])
        assert wrong_path.startswith("HTTP/1.0 403")
        assert len(upstream.instances) == 1  # one anonymous upstream call for all three
        call = upstream.instances[0].calls[0]
        assert not any(key.lower() == "authorization" for key in call[2])
    finally:
        server.shutdown()
        server.server_close()
