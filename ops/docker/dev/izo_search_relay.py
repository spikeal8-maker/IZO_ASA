"""Bounded search-only relay on a dedicated private Unix socket."""
from __future__ import annotations

import http.client
import json
import os
import re
import socketserver
import stat
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler
from pathlib import Path

UPSTREAM_HOST = "127.0.0.1"
UPSTREAM_PORT = 8080
EXPECTED_HOST = "izo-search-relay.invalid"
SOCKET = Path("/run/izo-search/relay.sock")
DIR_UID, DIR_GID, DIR_MODE = 10011, 10001, 0o750
SOCKET_MODE = 0o660
SEARCH_PATH = "/search"
HEALTHZ_PATH = "/healthz"
MAX_QUERY_LENGTH = 512  # decoded characters
MAX_URL_LENGTH = 2048   # total URL length
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
CONNECT_TIMEOUT_SECONDS = 3
CONNECTION_TIMEOUT_SECONDS = 3
SEARCH_DEADLINE_SECONDS = 10.0
# Per-recv idle window; distinct from the total deadline.
UPSTREAM_IDLE_TIMEOUT_SECONDS = 5.0
# One raw recv per loop iteration keeps the deadline check exact.
RESPONSE_READ_CHUNK = 65536
ALLOWED_MODES = frozenset({"web", "images"})
SEARCH_ENGINES = {"web": ("general", "bing,duckduckgo,wikipedia"), "images": ("images", "bing images,duckduckgo images")}
QUERY_VALID = re.compile(r"^[^\r\n\x00-\x1f\x7f]+$", re.ASCII)

def error(code: str) -> bytes:
    """One bounded sanitized error body; never an upstream message."""
    return json.dumps({"error": {"code": code}}, ensure_ascii=False).encode("utf-8")

def parse_query(query_string: str) -> tuple[str, str]:
    """Parse and validate the bounded query parameters."""
    if len(query_string) > MAX_URL_LENGTH - len(SEARCH_PATH):
        raise ValueError("RELAY_QUERY_TOO_LARGE")

    pairs = urllib.parse.parse_qsl(query_string, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=2)
    if not pairs:
        raise ValueError("RELAY_QUERY_MISSING")

    params = {}
    for key, value in pairs:
        if key in params:
            raise ValueError("RELAY_QUERY_DUPLICATE")
        params[key] = value

    if set(params) - {"q", "mode"}:
        raise ValueError("RELAY_QUERY_UNKNOWN")

    q = params.get("q", "")
    if not q.strip():
        raise ValueError("RELAY_QUERY_MISSING")
    if len(q) > MAX_QUERY_LENGTH:
        raise ValueError("RELAY_QUERY_TOO_LARGE")
    if not QUERY_VALID.fullmatch(q):
        raise ValueError("RELAY_QUERY_INVALID")

    mode = params.get("mode", "web")
    if mode not in ALLOWED_MODES:
        raise ValueError("RELAY_MODE_INVALID")

    return q.strip(), mode

def build_upstream_url(q: str, mode: str) -> str:
    """Build the fixed allowlisted upstream URL; never includes credentials."""
    category, engines = SEARCH_ENGINES[mode]
    query = urllib.parse.urlencode({
        "q": q, "categories": category, "engines": engines,
        "language": "ru-RU", "safesearch": 2, "format": "json",
    })
    url = f"{SEARCH_PATH}?{query}"
    if len(url) > MAX_URL_LENGTH:
        raise ValueError("RELAY_URL_TOO_LARGE")
    return url

def fetch_search(q: str, mode: str, deadline: float) -> tuple[int, bytes]:
    """One fixed-origin credential-free HTTP GET; never retried."""
    if deadline - time.monotonic() <= 0:
        raise TimeoutError("RELAY_DEADLINE")

    url = build_upstream_url(q, mode)
    conn = http.client.HTTPConnection(
        UPSTREAM_HOST, UPSTREAM_PORT,
        timeout=min(CONNECT_TIMEOUT_SECONDS, deadline - time.monotonic()),
    )
    sock = None
    resp = None
    try:
        conn.request("GET", url, headers={
            "Accept": "application/json", "Accept-Encoding": "identity",
        })
        # Captured before getresponse(): a will_close response detaches and
        sock = conn.sock
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("RELAY_DEADLINE")
        # Bound the header wait: each recv stops at the idle window and
        sock.settimeout(min(UPSTREAM_IDLE_TIMEOUT_SECONDS, remaining))
        resp = conn.getresponse()
        if deadline - time.monotonic() <= 0:
            raise TimeoutError("RELAY_DEADLINE")  # header phase consumed it
        if resp.status != 200:
            return 502, error("RELAY_UPSTREAM_ERROR")
        media = resp.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        encoding = (resp.getheader("Content-Encoding", "") or "").strip().lower()
        if media != "application/json" or encoding not in ("", "identity"):
            return 502, error("RELAY_UPSTREAM_ERROR")
        if resp.chunked:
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
        return

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        return

    def reply(self, status: int, data: bytes = b"") -> None:
        if self.request_version == "HTTP/0.9":
            self.request_version = "HTTP/1.0"
        self.send_response_only(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        if data:
            self.wfile.write(data)

    def serve_search(self, q: str, mode: str, deadline: float) -> None:
        try:
            status, data = fetch_search(q, mode, deadline)
        except TimeoutError:
            status, data = 504, error("RELAY_TIMEOUT")
        except (OSError, http.client.HTTPException, ValueError):
            status, data = 502, error("RELAY_UPSTREAM_ERROR")
        self.reply(status, data)

    def send_error(self, code, message=None, explain=None):
        self.reply(code, error("RELAY_INVALID_HTTP"))

    def do_GET(self) -> None:
        if self.request_version not in {"HTTP/1.0", "HTTP/1.1"}:
            self.reply(400, error("RELAY_INVALID_HTTP"))
            return
        if self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Content-Length") not in (None, ["0"]):
            self.reply(400, error("RELAY_BODY_INVALID"))
            return
        if any(self.headers.get_all(name) for name in ("Authorization", "Proxy-Authorization", "X-API-Key")):
            self.reply(401, error("RELAY_UNAUTHORIZED"))
            return
        if self.headers.get_all("Cookie"):
            self.reply(401, error("RELAY_COOKIE_FORBIDDEN"))
            return
        if self.path == HEALTHZ_PATH:
            self.reply(200, b'{"ok":true}')
            return
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or hosts[0].strip().lower() != EXPECTED_HOST:
            self.reply(400, error("RELAY_HOST_INVALID"))
            return
        if self.path != SEARCH_PATH and not self.path.startswith(SEARCH_PATH + "?"):
            self.reply(403, error("RELAY_FORBIDDEN"))
            return
        query_string = ""
        if "?" in self.path:
            query_string = self.path.split("?", 1)[1]
        try:
            q, mode = parse_query(query_string)
        except ValueError as exc:
            code = str(exc) if re.fullmatch(r"RELAY_[A-Z_]+", str(exc)) else "RELAY_QUERY_INVALID"
            self.reply(400, error(code))
            return
        self.serve_search(q, mode, time.monotonic() + SEARCH_DEADLINE_SECONDS)

    def deny(self) -> None:
        self.reply(403, error("RELAY_FORBIDDEN"))

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = do_TRACE = do_CONNECT = deny

def main() -> None:
    import fcntl  # Linux-only entry point; contract tests run on Windows.

    root = SOCKET.parent.stat()
    if (root.st_uid, root.st_gid, stat.S_IMODE(root.st_mode)) != (DIR_UID, DIR_GID, DIR_MODE):
        raise SystemExit("Incorrect owner or permissions on the dedicated search socket directory")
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
