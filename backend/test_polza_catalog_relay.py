"""POLZA-CATALOG-RELAY-001: the catalog-only relay wire contract.

No real network: in-process fakes plus raw synthetic sockets — an AF_UNIX
pair (skipped where unavailable; runs in the Linux dev image) and a vendor
pair with real http.client parsing. Proves one anonymous credential-free
GET, denial of every other method/path/query, no Authorization
acceptance/forwarding, no redirect following, bounded bodies, a TOTAL
deadline beyond a bare idle timeout, and byte-identity of the relays.
"""
import hashlib
import http.client
import importlib.util
import io
import json
import socket
import ssl
import threading
import time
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
CHAT_SHA256 = "1E267EF09F96870B6F58A858A25C3D19563C97871BA0B80A68F4CB544BCCDE44"
HOST_HEADER = "Host: polza-relay.invalid"
CATALOG = json.dumps({"data": [{"id": "synth/model-0", "top_provider": {"pricing": {
    "currency": "RUB", "prompt_per_million": "7.5", "completion_per_million": "22.5"}}}]}).encode()


def test_existing_relays_stay_byte_identical():
    # The catalog relay must never open or join the authenticated routes.
    relay_root = ROOT / "ops/docker/dev"
    assert hashlib.sha256((relay_root / "polza_readonly_relay.py").read_bytes()).hexdigest().upper() == READONLY_SHA256
    # The chat relay uses canonical LF; a Windows checkout may use CRLF.
    chat = (relay_root / "polza_chat_relay.py").read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(chat).hexdigest().upper() == CHAT_SHA256


def test_compose_is_profiled_and_has_no_public_port():
    text = (ROOT / "ops/docker/dev/compose.polza-catalog.yml").read_text(encoding="utf-8")
    assert "profiles:" in text and "polza-catalog" in text  # off by default
    assert "ports:" not in text  # no public port, ever
    assert "pull_policy: never" in text and "cap_drop: [ALL]" in text


# --- fake upstream (in-process; never the real network) ------------------------


class FakeResponse:
    """In-process stand-in for http.client.HTTPResponse after begin(): the
    exact surface fetch_catalog uses, with reads and timeouts recorded."""

    def __init__(self, status=200, media="application/json", data=b"{}", length=None, chunked=False):
        self.status = status
        self.media = media
        self.length = len(data) if length is None else length
        self.chunked = chunked
        self.reads = []
        self._data = data
        self._offset = 0
        owner = self

        class FakeFP:
            def read1(self, size):
                owner.reads.append(size)
                chunk = owner._data[owner._offset:owner._offset + size]
                owner._offset += len(chunk)
                return chunk

        self.fp = FakeFP()

    def getheader(self, name, default=None):
        if name == "Content-Type":
            return self.media
        return default

    def close(self):
        self.closed = True  # models HTTPResponse.close(): releases the detached fp


class FakeSock:
    def __init__(self):
        self.timeouts = []

    def settimeout(self, value):
        self.timeouts.append(value)

    def close(self):
        pass


@pytest.fixture
def upstream(monkeypatch):
    """Record every upstream attempt; serve a canned response or error."""
    state = SimpleNamespace(instances=[], response=FakeResponse(data=CATALOG), error=None)

    class FakeHTTPSConnection:
        def __init__(self, host, port, *, context=None, timeout=None):
            self.host, self.port, self.context, self.timeout = host, port, context, timeout
            self.sock = FakeSock()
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
    upstream.response = FakeResponse(status=302)
    response = run_handler(get_packet())
    assert status_of(response) == "502"
    assert json.loads(body_of(response)) == {"error": {"code": "RELAY_UPSTREAM_ERROR"}}
    assert b"elsewhere" not in response and b"Location" not in response
    assert len(upstream.instances) == 1  # exactly one attempt, never followed


def test_declared_oversize_fails_before_reading_any_body(upstream):
    upstream.response = FakeResponse(data=b"", length=relay.MAX_RESPONSE_BYTES + 1)
    assert status_of(run_handler(get_packet())) == "502"
    assert upstream.response.reads == []  # no buffering for an impossible body


def test_chunked_framing_is_rejected(upstream):
    upstream.response = FakeResponse(data=b"{}", chunked=True)
    assert status_of(run_handler(get_packet())) == "502"
    assert upstream.response.reads == []  # framing bytes never leak through


def test_truncated_declared_body_fails_closed(upstream):
    upstream.response = FakeResponse(data=b"x" * 40, length=100)
    assert status_of(run_handler(get_packet())) == "502"


def test_eof_terminated_body_is_accepted_within_bounds(upstream):
    upstream.response = FakeResponse(data=b'{"data":[]}', length=None)
    result = run_handler(get_packet())
    assert status_of(result) == "200" and body_of(result) == b'{"data":[]}'


def test_representative_sized_catalog_passes_through_byte_exact(upstream):
    # Realistic scale: above the measured 782055-byte production response,
    # below the 2 MiB bound, consumed one raw recv at a time.
    data = json.dumps({"data": [
        {"id": f"synth/model-{index:03d}", "description": "R" * 1900,
         "top_provider": {"pricing": {"currency": "RUB", "prompt_per_million": "7.50",
                                      "completion_per_million": "22.50"}}}
        for index in range(387)]}, ensure_ascii=False).encode("utf-8")
    assert len(data) > 782_055
    upstream.response = FakeResponse(data=data)
    result = run_handler(get_packet())
    assert status_of(result) == "200" and body_of(result) == data
    assert upstream.response.reads
    assert all(size <= relay.RESPONSE_READ_CHUNK for size in upstream.response.reads)


def test_every_recv_is_bounded_by_idle_and_remaining_budget(upstream):
    run_handler(get_packet())
    timeouts = upstream.instances[0].sock.timeouts
    assert timeouts
    assert all(0 < value <= relay.UPSTREAM_IDLE_TIMEOUT_SECONDS for value in timeouts)


def test_total_deadline_is_shorter_than_the_app_consumer_timeout():
    # App consumer: CATALOG_TIMEOUT_SECONDS = 15 in POLZA-READONLY-PRICING-CATALOG-001.
    assert relay.CATALOG_DEADLINE_SECONDS < 15.0
    assert relay.UPSTREAM_IDLE_TIMEOUT_SECONDS > 0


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
    # A 200 JSON-typed body passes through byte-exact; malformed schemas fail
    # closed on the consumer side, never by rewriting inside the relay.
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


def test_slow_drip_body_stops_at_the_total_deadline(monkeypatch):
    # The vendor connection is a socket pair; the upstream keeps making
    # progress with chunks that never finish — only the TOTAL deadline stops
    # it, never a bare idle timeout that resets. No real network.
    monkeypatch.setattr(relay, "CATALOG_DEADLINE_SECONDS", 2.0)
    monkeypatch.setattr(relay, "UPSTREAM_IDLE_TIMEOUT_SECONDS", 5.0)  # idle > total
    client, server = socket.socketpair()
    progress = {"bytes": 0}

    def drip():
        try:
            server.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                           b"Content-Length: 500000\r\n\r\n")
            while True:
                server.sendall(b"x" * 64)
                progress["bytes"] += 64
                time.sleep(0.04)
        except OSError:
            pass  # the relay closes the connection at the deadline

    thread = threading.Thread(target=drip, daemon=True)
    thread.start()

    class LocalHTTPS(http.client.HTTPConnection):
        def __init__(self, host, port, **kwargs):
            super().__init__(host, port, timeout=kwargs.get("timeout"))

        def connect(self):
            self.sock = client  # the synthetic pair: no TLS, no network

    monkeypatch.setattr(http.client, "HTTPSConnection", LocalHTTPS)
    started = time.monotonic()
    try:
        result = run_handler(get_packet())
        elapsed = time.monotonic() - started
        assert status_of(result) == "504"
        assert json.loads(body_of(result)) == {"error": {"code": "RELAY_TIMEOUT"}}
        assert elapsed < 8.0  # bounded by the patched 2s deadline, not the drip
        assert progress["bytes"] > 1024  # the upstream genuinely kept making progress
    finally:
        client.close()
        server.close()


# --- real HTTP parsing over a synthetic socket pair (no network) ----------------


def local_upstream(raw: bytes, hold: float = 0.0):
    """Serve canned raw HTTP/1.1 over a socket pair (real http.client
    parsing); drains the request first — closing with unread data resets on
    Windows; `hold` keeps the connection open past an incomplete response."""
    client, server = socket.socketpair()

    def serve():
        try:
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = server.recv(65536)
                if not chunk:
                    return
                buf += chunk
            server.sendall(raw)
            if hold:
                time.sleep(hold)
        except OSError:
            pass
        try:
            server.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        server.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return client, thread


def injected_https(client):
    """Real request/response machinery with the vendor socket injected.
    Subclasses HTTPConnection, not HTTPSConnection: patching the module
    global would break its super() chain; TLS is irrelevant without a
    network (``context=`` is swallowed)."""

    class InjectedHTTPS(http.client.HTTPConnection):
        def __init__(self, host, port, **kwargs):
            super().__init__(host, port, timeout=kwargs.get("timeout"))

        def connect(self):
            self.sock = client

    return InjectedHTTPS


@pytest.mark.parametrize("framing", [
    b"Content-Length: " + str(len(CATALOG)).encode() + b"\r\nConnection: close\r\n",
    b"",  # no Content-Length: the body is read to EOF under the same bounds
])
def test_will_close_body_is_read_through_the_detached_transport(monkeypatch, framing):
    # Real parsing: a will_close response (Connection: close, or EOF with no
    # declared length) detaches and closes conn.sock inside getresponse(), so
    # the body read must use the separately captured transport — the exact
    # gap the HTTP contract review found in the deadline fix.
    raw = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
           + framing + b"\r\n" + CATALOG)
    client, thread = local_upstream(raw)
    monkeypatch.setattr(http.client, "HTTPSConnection", injected_https(client))
    try:
        result = run_handler(get_packet())
        assert status_of(result) == "200" and body_of(result) == CATALOG
    finally:
        client.close()
        thread.join(timeout=5)


def test_incomplete_response_headers_stop_at_the_synthetic_deadline(monkeypatch):
    # Headers that start but never complete: the header wait must stop at the
    # total exchange budget, not a bare socket timeout that resets per byte.
    # `hold` keeps the pair open past the incomplete headers (no EOF, no 502).
    monkeypatch.setattr(relay, "CATALOG_DEADLINE_SECONDS", 1.0)
    monkeypatch.setattr(relay, "UPSTREAM_IDLE_TIMEOUT_SECONDS", 1.0)
    client, _ = local_upstream(
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n", hold=5)
    monkeypatch.setattr(http.client, "HTTPSConnection", injected_https(client))
    started = time.monotonic()
    try:
        result = run_handler(get_packet())
        elapsed = time.monotonic() - started
        assert status_of(result) == "504"
        assert json.loads(body_of(result)) == {"error": {"code": "RELAY_TIMEOUT"}}
        assert elapsed < 8.0  # bounded by the synthetic budget, not the stall
    finally:
        client.close()  # the daemon server thread exits on its own after hold


# --- targeted real-socket fixture (AF_UNIX; skipped on hosts without it) --------

requires_af_unix = pytest.mark.skipif(
    not hasattr(socket, "AF_UNIX"), reason="AF_UNIX unavailable on this host (runs in the Linux dev image)")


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
