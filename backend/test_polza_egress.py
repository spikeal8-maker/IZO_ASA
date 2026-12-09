"""Contract checks for the test-only Polza relay; no real outbound requests."""
import importlib.util
import io
from pathlib import Path
import ssl

import pytest

MODULE = Path(__file__).resolve().parents[1] / "ops/docker/dev/polza_readonly_relay.py"
SPEC = importlib.util.spec_from_file_location("polza_readonly_relay", MODULE)
relay = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(relay)
AUTH = "Bearer pza_synthetic_test_value"


class Response:
    def __init__(self, status, content=b"", media="application/json"):
        self.status, self.content, self.media = status, content, media

    def getheader(self, header, default):
        assert header == "Content-Type"
        return self.media

    def read(self, length):
        return self.content[:length]


@pytest.mark.parametrize(("response", "expected"), [
    (Response(200, b'{"ok":true}'), (200, b'{"ok":true}')),
    (Response(401, b"private"), (401, b"")),
    (Response(302, b"redirect"), (502, b"")),
    (Response(200, b"<html>", "text/html"), (502, b"")),
    (Response(200, b"x" * (relay.MAX_BYTES + 1)), (502, b"")),
])
def test_upstream_is_fixed_tls_and_response_bounded(monkeypatch, response, expected):
    calls = []

    class Connection:
        def __init__(self, host, port, context, timeout):
            assert host == "polza.ai" and port == 443
            assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
            assert timeout == 5

        def request(self, method, path, headers):
            calls.append((method, path, headers))

        def getresponse(self):
            return response

        def close(self):
            pass

    monkeypatch.setattr(relay.http.client, "HTTPSConnection", Connection)
    assert relay.fetch("/api/v2/balance", AUTH) == expected
    assert calls == [("GET", "/api/v2/balance", {"Accept": "application/json", "Authorization": AUTH})]
    with pytest.raises(ValueError):
        relay.fetch("https://example.invalid/", AUTH)
    with pytest.raises(ValueError):
        relay.fetch("/api/v2/balance", "Bearer invalid")


@pytest.mark.parametrize(("request_line", "headers", "expected", "forwarded"), [
    ("GET /healthz", "", 200, None),
    ("GET /api/v1/key", f"Authorization: {AUTH}", 200, "/api/v1/key"),
    ("GET /api/v2/balance", f"Authorization: {AUTH}", 200, "/api/v2/balance"),
    ("GET /api/v1/key", "", 401, None),
    ("GET /api/v1/key", f"Authorization: {AUTH}\r\nContent-Length: 1", 403, None),
    ("GET /api/v1/key?extra=1", f"Authorization: {AUTH}", 403, None),
    ("GET https://example.invalid/api/v1/key", f"Authorization: {AUTH}", 403, None),
    ("POST /api/v1/chat/completions", f"Authorization: {AUTH}", 403, None),
    ("CONNECT example.invalid:443", f"Authorization: {AUTH}", 403, None),
])
def test_request_policy(monkeypatch, request_line, headers, expected, forwarded):
    requests = []

    def synthetic(path, auth):
        requests.append((path, auth))
        return 200, b'{"ok":true}'

    packet = f"{request_line} HTTP/1.0\r\n{headers}\r\n\r\n".encode()

    class MemoryHandler(relay.Handler):
        def setup(self):
            self.rfile = io.BytesIO(packet)
            self.wfile = output

        def finish(self):
            return

    monkeypatch.setattr(relay, "fetch", synthetic)
    output = io.BytesIO()
    MemoryHandler(None, None, None)
    response = output.getvalue()
    assert int(response.split(b" ", 2)[1]) == expected
    assert b"Cache-Control: no-store" in response
    assert requests == ([(forwarded, AUTH)] if forwarded else [])
