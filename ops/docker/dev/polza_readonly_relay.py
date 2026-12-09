"""Opt-in Polza key/balance relay. Never accepts an upstream URL from a client."""
from __future__ import annotations

import http.client
from http.server import BaseHTTPRequestHandler
import os
from pathlib import Path
import re
import socketserver
import ssl
import stat

HOST = "polza.ai"
ALLOWED = frozenset({"/api/v1/key", "/api/v2/balance"})
KEY = re.compile(r"Bearer pza_[A-Za-z0-9_-]{8,508}", re.ASCII)
SOCKET = Path("/run/izo-polza/polza.sock")
MAX_BYTES = 16_384
STATUS = frozenset({200, 400, 401, 403, 429})
TLS = ssl.create_default_context()


def fetch(path: str, auth: str) -> tuple[int, bytes]:
    if path not in ALLOWED or not KEY.fullmatch(auth):
        raise ValueError("unapproved Polza request")
    conn = http.client.HTTPSConnection(HOST, 443, context=TLS, timeout=5)
    try:
        conn.request("GET", path, headers={"Accept": "application/json", "Authorization": auth})
        resp = conn.getresponse()
        # Never pass provider errors, headers, redirects, or cookies to the app.
        if resp.status not in STATUS:
            return 502, b""
        if resp.status != 200:
            return resp.status, b""
        if resp.getheader("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            return 502, b""
        data = resp.read(MAX_BYTES + 1)
        return (200, data) if len(data) <= MAX_BYTES else (502, b"")
    finally:
        conn.close()


class Server(getattr(socketserver, "UnixStreamServer", socketserver.TCPServer)):
    request_queue_size = 8

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(3)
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

    def do_GET(self) -> None:
        if self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Content-Length") not in (None, ["0"]):
            self.reply(403)
            return
        if self.path == "/healthz":
            self.reply(200, b'{"ok":true}')
            return
        if self.path not in ALLOWED:
            self.reply(403)
            return
        keys = self.headers.get_all("Authorization") or []
        if len(keys) != 1 or not KEY.fullmatch(keys[0]):
            self.reply(401)
            return
        try:
            status, data = fetch(self.path, keys[0])
        except (OSError, http.client.HTTPException, ValueError):
            status, data = 502, b""
        self.reply(status, data)

    def deny(self) -> None:
        self.reply(403)

    do_POST = do_PUT = do_PATCH = do_DELETE = do_CONNECT = do_OPTIONS = do_HEAD = deny


def main() -> None:
    import fcntl  # Linux-only entry point; module contract tests run on Windows.

    root = SOCKET.parent.stat()
    if (root.st_uid, root.st_gid, stat.S_IMODE(root.st_mode)) != (10005, 10001, 0o750):
        raise SystemExit("Incorrect owner or permissions on dedicated socket directory")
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
            SOCKET.chmod(0o660)
            server.serve_forever()
    finally:
        os.close(lock)


if __name__ == "__main__":
    main()
