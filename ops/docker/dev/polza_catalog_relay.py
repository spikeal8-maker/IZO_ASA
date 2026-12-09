"""Bounded catalog-only Polza relay on a dedicated private Unix socket.

Separate from the accepted read-only key/balance relay
(polza_readonly_relay.py, which stays byte-identical and serves only the
two authenticated actions) and from the authenticated chat relay
(polza_chat_relay.py). This server exposes exactly one anonymous,
credential-free route — GET /api/v1/models — plus a /healthz liveness probe
for deployment checks. It never accepts, logs, echoes or forwards an
Authorization header: the catalog is public reference data and the IZO app
consumer (POLZA-READONLY-PRICING-CATALOG-001) connects without credentials,
so any credential on this socket is refused here and never leaves the
process.

The upstream is exactly one fixed HTTPS origin (polza.ai:443) with default
TLS validation. Redirects are never followed, nothing is retried, and
errors are bounded and sanitized: a fixed uppercase code only, never an
upstream message, header, body or redirect target.

Exact timeout and size guarantees (these are distinct mechanisms):
- Total upstream deadline: CATALOG_DEADLINE_SECONDS (12s), strictly
  shorter than the app consumer timeout (15s in
  POLZA-READONLY-PRICING-CATALOG-001). It is re-checked before the
  request, around the header wait and between body chunks, and every
  raw recv is bounded by the remaining budget, so an upstream that
  keeps making progress with slow chunks still stops at the deadline
  and the single serialized server is never occupied past the caller's
  patience. The guarantee is nominal with respect to DNS: name
  resolution inside create_connection is not bounded by a socket
  deadline (a platform limitation), so it is not claimed as
  DNS-inclusive.
- Header wait: bounded per recv by the idle window and never by more
  than the remaining total budget; the total deadline is re-checked as
  soon as the headers complete.
- Per-recv idle window: UPSTREAM_IDLE_TIMEOUT_SECONDS (5s). It bounds
  one recv; it is not the total deadline and not a body limit.
- Body limit: MAX_RESPONSE_BYTES (2 MiB, above the measured production
  catalog and above the 780914-byte direct credential-free HTTP/1.1
  observation). A declared Content-Length above the limit fails
  immediately, chunked framing is rejected, and a truncated declared
  body fails closed. A body without Content-Length is read to EOF
  under the same bounds. The supported wire matches the observed
  production shape (HTTP/1.1 200, application/json, Content-Length)
  and is not broadened.
- Transport handle: getresponse() may detach and close conn.sock on a
  "Connection: close" response (will_close); the body is then read
  through a separately captured socket handle, closed together with
  the response at the end of every request.

Application access is Unix-socket only on a dedicated directory with its
own owner and group; there is no public port, no TCP listener, and the
process starts only when explicitly launched (the companion
compose.polza-catalog.yml is profiled and off by default). Deployment and
activation are out of scope for this package.
"""
from __future__ import annotations

import http.client
import json
import os
import socketserver
import ssl
import stat
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

HOST = "polza.ai"
PORT = 443
EXPECTED_HOST = "polza-relay.invalid"
SOCKET = Path("/run/izo-polza-catalog/catalog.sock")
# Dedicated owner/group for the catalog relay directory, distinct from the
# read-only relay (10005:10001) and the chat relay (10006:10001). The
# deployment authorization is separate; nothing here opens a port or a
# tunnel.
DIR_UID, DIR_GID, DIR_MODE = 10007, 10001, 0o750
SOCKET_MODE = 0o660
MODELS_PATH = "/api/v1/models"
HEALTHZ_PATH = "/healthz"
# Above the measured production catalog (782055 bytes, 1Panel 1f8f317) and
# equal to the app-side consumer cap; anything larger fails closed.
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
CONNECT_TIMEOUT_SECONDS = 5
CONNECTION_TIMEOUT_SECONDS = 5
# Enforced TOTAL upstream budget. Strictly shorter than the app consumer
# timeout (CATALOG_TIMEOUT_SECONDS = 15 in POLZA-READONLY-PRICING-CATALOG-
# 001) so the relay always answers — or sanitizes — before the consumer
# gives up, and the single serialized server is never occupied past the
# caller's patience. Unlike a bare socket timeout this is not reset by an
# upstream that keeps making progress with slow chunks.
CATALOG_DEADLINE_SECONDS = 12.0
# Per-recv idle window; distinct from the total deadline and from the
# body limit (see the module docstring).
UPSTREAM_IDLE_TIMEOUT_SECONDS = 5.0
# One raw recv per loop iteration keeps the deadline check exact.
RESPONSE_READ_CHUNK = 65536
TLS = ssl.create_default_context()


def error(code: str) -> bytes:
    """One bounded sanitized error body; never an upstream message."""
    return json.dumps({"error": {"code": code}}, ensure_ascii=False).encode("utf-8")


def fetch_catalog(deadline: float) -> tuple[int, bytes]:
    """One fixed-origin credential-free HTTPS GET; never retried.

    The connected transport is kept in a local handle: getresponse() may
    detach and close conn.sock when the response says "Connection: close"
    (will_close), and the body then lives on the detached socket file
    object while conn.sock is already None. Both bounds are enforced as
    distinct mechanisms: the header wait is bounded per recv by the idle
    window and never by more than the remaining total budget (the total
    deadline is re-checked as soon as the headers complete), and the body
    read enforces the absolute total deadline even when the upstream keeps
    making progress with slow chunks — every iteration performs exactly one
    raw recv bounded by the remaining budget (``resp.fp.read1``) and
    re-checks the clock. Name resolution is not bounded by a socket
    deadline (a platform limitation), so the total guarantee is nominal
    with respect to DNS.
    """
    if deadline - time.monotonic() <= 0:
        raise TimeoutError("RELAY_DEADLINE")
    conn = http.client.HTTPSConnection(
        HOST, PORT, context=TLS,
        timeout=min(CONNECT_TIMEOUT_SECONDS, deadline - time.monotonic()),
    )
    sock = None
    resp = None
    try:
        # No Authorization is ever attached: the catalog route is anonymous.
        conn.request("GET", MODELS_PATH, headers={
            "Accept": "application/json", "Accept-Encoding": "identity",
        })
        # Captured before getresponse(): a will_close response detaches and
        # closes conn.sock, leaving the body on the detached file object.
        sock = conn.sock
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("RELAY_DEADLINE")
        # Bound the header wait: each recv stops at the idle window and
        # never at more than the remaining total budget.
        sock.settimeout(min(UPSTREAM_IDLE_TIMEOUT_SECONDS, remaining))
        resp = conn.getresponse()
        if deadline - time.monotonic() <= 0:
            raise TimeoutError("RELAY_DEADLINE")  # header phase consumed it
        if resp.status != 200:
            # A 3xx Location or any other non-200 is never followed and
            # never echoed; it collapses into one sanitized code.
            return 502, error("RELAY_UPSTREAM_ERROR")
        media = resp.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        encoding = (resp.getheader("Content-Encoding", "") or "").strip().lower()
        if media != "application/json" or encoding not in ("", "identity"):
            return 502, error("RELAY_UPSTREAM_ERROR")
        if resp.chunked:
            # Chunked framing is rejected: the fixed vendor sends a plain
            # Content-Length body, and framing bytes must never leak through.
            return 502, error("RELAY_UPSTREAM_ERROR")
        length = resp.length
        if length is not None and length > MAX_RESPONSE_BYTES:
            return 502, error("RELAY_UPSTREAM_ERROR")  # declared-oversize, no read
        limit = length if length is not None else MAX_RESPONSE_BYTES + 1
        data = bytearray()
        while len(data) < limit:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("RELAY_DEADLINE")
            sock.settimeout(min(UPSTREAM_IDLE_TIMEOUT_SECONDS, remaining))
            chunk = resp.fp.read1(min(RESPONSE_READ_CHUNK, limit - len(data)))
            if not chunk:
                break  # EOF
            data.extend(chunk)
        if len(data) > MAX_RESPONSE_BYTES or (length is not None and len(data) < length):
            return 502, error("RELAY_UPSTREAM_ERROR")  # oversized or truncated
        return 200, bytes(data)
    finally:
        # Deadline handles are cleaned up per request: conn.close() releases
        # an attached transport, resp.close() releases the detached file
        # object, and the captured handle is closed idempotently either way.
        conn.close()
        if resp is not None:
            resp.close()
        if sock is not None:
            sock.close()


class Server(getattr(socketserver, "UnixStreamServer", socketserver.TCPServer)):
    request_queue_size = 8

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(CONNECTION_TIMEOUT_SECONDS)
        return conn, addr

    def handle_error(self, request, client_address):
        # Socket failures must not produce request contents in logs.
        return


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        return

    def reply(self, status: int, data: bytes = b"") -> None:
        self.send_response_only(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        if data:
            self.wfile.write(data)

    def serve_catalog(self, deadline: float) -> None:
        try:
            status, data = fetch_catalog(deadline)
        except TimeoutError:
            status, data = 504, error("RELAY_TIMEOUT")
        except (OSError, http.client.HTTPException, ValueError):
            status, data = 502, error("RELAY_UPSTREAM_ERROR")
        self.reply(status, data)

    def do_GET(self) -> None:
        if self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Content-Length") not in (None, ["0"]):
            self.reply(400, error("RELAY_BODY_INVALID"))
            return
        if self.headers.get_all("Authorization"):
            # The catalog is credential-free: any Authorization on this
            # socket is refused here and is never logged, echoed or
            # forwarded upstream.
            self.reply(401, error("RELAY_UNAUTHORIZED"))
            return
        # The liveness probe answers without a Host or upstream contact so
        # the compose healthcheck can stay a bare AF_UNIX request.
        if self.path == HEALTHZ_PATH:
            self.reply(200, b'{"ok":true}')
            return
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or hosts[0].strip().lower() != EXPECTED_HOST:
            self.reply(400, error("RELAY_HOST_INVALID"))
            return
        if self.path != MODELS_PATH:
            # Exact match only: query strings, extra segments and sibling
            # authenticated routes (/api/v1/key, /api/v2/balance) are denied.
            self.reply(403, error("RELAY_FORBIDDEN"))
            return
        self.serve_catalog(time.monotonic() + CATALOG_DEADLINE_SECONDS)

    def deny(self) -> None:
        self.reply(403, error("RELAY_FORBIDDEN"))

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = do_TRACE = do_CONNECT = deny


def main() -> None:
    import fcntl  # Linux-only entry point; contract tests run on Windows.

    root = SOCKET.parent.stat()
    if (root.st_uid, root.st_gid, stat.S_IMODE(root.st_mode)) != (DIR_UID, DIR_GID, DIR_MODE):
        raise SystemExit("Incorrect owner or permissions on the dedicated catalog socket directory")
    os.umask(0o077)
    lock = os.open(SOCKET.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            old = SOCKET.lstat()
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISSOCK(old.st_mode) or old.st_uid != os.getuid():
                raise SystemExit("Unexpected socket path")
            SOCKET.unlink()
        with Server(str(SOCKET), Handler) as server:
            SOCKET.chmod(SOCKET_MODE)
            server.serve_forever()
    finally:
        os.close(lock)


if __name__ == "__main__":
    main()
