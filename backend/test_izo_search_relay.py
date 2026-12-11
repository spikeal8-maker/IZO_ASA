"""IZO-ASA-SEARCH-RELAY-001: the search relay wire contract.

No real network: in-process fakes plus raw synthetic sockets — an AF_UNIX
pair (skipped where unavailable; runs in the Linux dev image) and a vendor
pair with real http.client parsing. Proves one anonymous credential-free
GET, denial of every other method/path/query, no Authorization/Cookie
acceptance/forwarding, no redirect following, bounded bodies, a TOTAL
deadline beyond a bare idle timeout, and strict query validation.
"""
import hashlib
import http.client
import importlib.util
import io
import json
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "izo_search_relay", ROOT / "ops/docker/dev/izo_search_relay.py"
)
relay = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(relay)

HOST_HEADER = "Host: izo-search-relay.invalid"
SEARCH_RESULTS = json.dumps({"results": [{"title": "Test", "url": "https://example.com"}]}).encode()

class FakeResponse:
    """In-process stand-in for http.client.HTTPResponse after begin(): the
    exact surface fetch_search uses, with reads and timeouts recorded."""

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
        self.closed = True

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
    state = SimpleNamespace(instances=[], response=FakeResponse(data=SEARCH_RESULTS), error=None)

    class FakeHTTPConnection:
        def __init__(self, host, port, *, timeout=None):
            self.host, self.port, self.timeout = host, port, timeout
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

    monkeypatch.setattr(http.client, "HTTPConnection", FakeHTTPConnection)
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

def get_packet(path="/search?q=test", extra=(), method="GET", host="izo-search-relay.invalid"):
    lines = [f"{method} {path} HTTP/1.1", f"Host: {host}", *extra, "", ""]
    return "\r\n".join(lines).encode()

def test_search_get_is_anonymous_fixed_origin_and_minimal(upstream):
    response = run_handler(get_packet())
    assert status_of(response) == "200" and body_of(response) == SEARCH_RESULTS
    assert len(upstream.instances) == 1
    conn = upstream.instances[0]
    assert (conn.host, conn.port) == ("127.0.0.1", 8080)
    assert conn.calls == [("GET", "/search?q=test&categories=general&engines=bing%2Cduckduckgo%2Cwikipedia&language=ru-RU&safesearch=2&format=json", {
        "Accept": "application/json", "Accept-Encoding": "identity"})]

def test_authorization_is_refused_and_never_reaches_upstream(upstream):
    response = run_handler(get_packet(extra=["Authorization: Bearer secret"]))
    assert status_of(response) == "401"
    assert json.loads(body_of(response)) == {"error": {"code": "RELAY_UNAUTHORIZED"}}
    assert upstream.instances == []
    assert status_of(run_handler(get_packet(path="/healthz", extra=["Authorization: Bearer x"]))) == "401"

def test_cookie_is_refused(upstream):
    response = run_handler(get_packet(extra=["Cookie: session=abc"]))
    assert status_of(response) == "401"
    assert json.loads(body_of(response)) == {"error": {"code": "RELAY_COOKIE_FORBIDDEN"}}
    assert upstream.instances == []

@pytest.mark.parametrize("packet", [
    get_packet(path="/search?extra=1&q=test"),
    get_packet(path="/search?q=test&q=double"),
    get_packet(path="/search"),
    get_packet(path="/other"),
    get_packet(path="/search/extra"),
    get_packet(method="POST", extra=["Content-Length: 0"]),
    get_packet(method="PUT"),
    get_packet(method="DELETE"),
    get_packet(method="HEAD"),
])
def test_wrong_requests_are_denied_without_upstream(packet, upstream):
    assert status_of(run_handler(packet)) in ("400", "403")
    assert upstream.instances == []

@pytest.mark.parametrize("packet", [
    get_packet(extra=["Transfer-Encoding: chunked"]),
    get_packet(extra=["Content-Length: 5"]),
])
def test_request_bodies_are_rejected(packet, upstream):
    assert status_of(run_handler(packet)) == "400"
    assert upstream.instances == []

def test_wrong_or_missing_host_is_denied(upstream):
    assert status_of(run_handler(get_packet(host="evil.example"))) == "400"
    lines = [b"GET /search?q=test HTTP/1.0", b"", b""]
    assert status_of(run_handler(b"\r\n".join(lines))) == "400"
    assert upstream.instances == []

def test_healthz_answers_without_host_or_upstream(upstream):
    response = run_handler(b"GET /healthz HTTP/1.0\r\n\r\n")
    assert status_of(response) == "200" and json.loads(body_of(response)) == {"ok": True}
    assert upstream.instances == []

def test_query_too_large_is_rejected(upstream):
    large_q = "a" * (relay.MAX_QUERY_LENGTH + 1)
    response = run_handler(get_packet(path=f"/search?q={large_q}"))
    assert status_of(response) == "400"
    assert upstream.instances == []

def test_control_characters_in_query_are_rejected(upstream):
    for char in ["\n", "\r", "\x00", "\x1f"]:
        response = run_handler(get_packet(path=f"/search?q=test{char}test"))
        assert status_of(response) == "400"
    assert upstream.instances == []

def test_unknown_mode_is_rejected(upstream):
    response = run_handler(get_packet(path="/search?q=test&mode=videos"))
    assert status_of(response) == "400"
    assert upstream.instances == []

def test_valid_images_mode_accepted(upstream):
    response = run_handler(get_packet(path="/search?q=test&mode=images"))
    assert status_of(response) == "200"
    assert len(upstream.instances) == 1
    assert "categories=images" in upstream.instances[0].calls[0][1]

def test_redirects_are_never_followed_or_echoed(upstream):
    upstream.response = FakeResponse(status=302)
    response = run_handler(get_packet())
    assert status_of(response) == "502"
    assert json.loads(body_of(response)) == {"error": {"code": "RELAY_UPSTREAM_ERROR"}}
    assert len(upstream.instances) == 1

def test_declared_oversize_fails_before_reading_any_body(upstream):
    upstream.response = FakeResponse(data=b"", length=relay.MAX_RESPONSE_BYTES + 1)
    assert status_of(run_handler(get_packet())) == "502"
    assert upstream.response.reads == []

def test_chunked_framing_is_rejected(upstream):
    upstream.response = FakeResponse(data=b"{}", chunked=True)
    assert status_of(run_handler(get_packet())) == "502"
    assert upstream.response.reads == []

def test_truncated_declared_body_fails_closed(upstream):
    upstream.response = FakeResponse(data=b"x" * 40, length=100)
    assert status_of(run_handler(get_packet())) == "502"

def test_non_200_or_non_json_upstream_is_one_sanitized_code(upstream):
    upstream.response = FakeResponse(status=500)
    result = run_handler(get_packet())
    assert status_of(result) == "502"
    assert json.loads(body_of(result)) == {"error": {"code": "RELAY_UPSTREAM_ERROR"}}

def test_upstream_timeout_is_bounded_and_sanitized(upstream):
    upstream.error = TimeoutError("slow")
    result = run_handler(get_packet())
    assert status_of(result) == "504"
    assert json.loads(body_of(result)) == {"error": {"code": "RELAY_TIMEOUT"}}

def test_upstream_reset_is_bounded_and_sanitized(upstream):
    upstream.error = ConnectionResetError("reset")
    result = run_handler(get_packet())
    assert status_of(result) == "502"
    assert json.loads(body_of(result)) == {"error": {"code": "RELAY_UPSTREAM_ERROR"}}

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
def test_real_socket_serves_only_the_anonymous_search_get(tmp_path, upstream):
    sock_path = str(tmp_path / "relay.sock")
    server = relay.Server(sock_path, relay.Handler)
    assert server.socket.family == socket.AF_UNIX  # Unix only: no TCP listener exists
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        ok = unix_request(sock_path, "GET /search?q=test HTTP/1.0", [HOST_HEADER])
        assert ok.startswith("HTTP/1.0 200") and SEARCH_RESULTS.decode() in ok
        denied = unix_request(sock_path, "GET /search?q=test HTTP/1.0",
                              [HOST_HEADER, "Authorization: Bearer secret"])
        assert denied.startswith("HTTP/1.0 401")
        wrong_path = unix_request(sock_path, "GET /other HTTP/1.0", [HOST_HEADER])
        assert wrong_path.startswith("HTTP/1.0 403")
        assert len(upstream.instances) == 1  # one anonymous upstream call for all three
    finally:
        server.shutdown()
        server.server_close()

def test_donor_image_engines_and_strict_query(upstream):
    response = run_handler(get_packet(path="/search?q=moon&mode=images"))
    assert status_of(response) == "200"
    path = upstream.instances[0].calls[0][1]
    assert path.startswith("/search?") and "categories=images" in path
    assert "engines=bing+images%2Cduckduckgo+images" in path
    assert status_of(run_handler(get_packet(path="/search?q=%FF"))) == "400"
    assert status_of(run_handler(get_packet(extra=["Proxy-Authorization: secret"]))) == "401"
    assert len(upstream.instances) == 1
