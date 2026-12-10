"""Bounded Polza inference relay for the private chat Unix socket.

Separate from the accepted read-only key/balance relay
(polza_readonly_relay.py, which stays byte-identical, GET-only and never
receives a chat request). This server accepts only the exact wire
contract of the accepted Polza app client (POLZA-PRIVATE-TRANSPORT-001):
plain HTTP on /run/izo-polza-chat/polza-chat.sock with the fixed
Host polza-relay.invalid, GET /api/v1/models and
POST /api/v1/chat/completions whose model must be an exact member of
a bounded owner/admin deployment allowlist read once at start from
POLZA_CHAT_RELAY_MODELS (at most 16 exact canonical provider/model
IDs; no implicit default, no wildcards; invalid or duplicate entries
fail closed). The catalog GET works without an allowlist and a
catalog row/price alone grants no POST permission and no release
activation.

A POST must carry the documented Polza field max_tokens as an integer.
This relay locally caps the value at 512, rejects invalid inputs before
dispatch, and forwards the bounded bytes unchanged.

It forwards to exactly one fixed HTTPS origin with default TLS
validation, never follows redirects and never retries a POST. Errors
are bounded and sanitized: a fixed uppercase code only, never an
upstream message, header or body, and the Authorization key or raw
request is never logged or echoed. Concurrency is serialized.
Deployment and activation are out of scope for this package.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import socketserver
import ssl
import stat
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

HOST = "polza.ai"
PORT = 443
EXPECTED_HOST = "polza-relay.invalid"
SOCKET = Path("/run/izo-polza-chat/polza-chat.sock")
# Dedicated owner/group for the chat relay directory, distinct from the
# read-only relay (10005:10001). Deployment authorization is separate.
DIR_UID, DIR_GID, DIR_MODE = 10006, 10001, 0o750
SOCKET_MODE = 0o660
MODELS_PATH = "/api/v1/models"
CHAT_PATH = "/api/v1/chat/completions"
# The bounded owner/admin deployment allowlist, read once at start from
# POLZA_CHAT_RELAY_MODELS. Unset means no chat permission at all (fail
# closed); there is no implicit default model and no wildcard syntax.
ALLOWLIST_ENV = "POLZA_CHAT_RELAY_MODELS"
MAX_ALLOWLIST_MODELS = 16
ALLOWLIST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._-]{0,199}", re.ASCII)
ALLOWED_ROLES = frozenset({"system", "user", "assistant"})
# Local ceiling; this is not a claim about the provider's own limit.
MIN_MAX_TOKENS = 1
MAX_MAX_TOKENS = 512
KEY = re.compile(r"Bearer pza_[A-Za-z0-9_-]{8,508}", re.ASCII)
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}", re.ASCII)
# Bounded request/response sizes and absolute per-request deadlines.
MAX_REQUEST_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_MESSAGES = 64
MAX_MESSAGE_CHARS = 16_384
CONNECT_TIMEOUT_SECONDS = 5
CONNECTION_TIMEOUT_SECONDS = 5
MODELS_DEADLINE_SECONDS = 20.0
CHAT_DEADLINE_SECONDS = 100.0
TLS = ssl.create_default_context()
# Populated once in main() from the environment; empty until then.
CHAT_MODEL_ALLOWLIST: frozenset[str] = frozenset()
# Sanitized upstream statuses; every other upstream outcome becomes 502.
UPSTREAM_STATUSES = {401: "RELAY_UPSTREAM_UNAUTHORIZED", 403: "RELAY_UPSTREAM_FORBIDDEN", 429: "RELAY_UPSTREAM_RATE_LIMITED"}


def parse_model_allowlist(raw: str | None) -> frozenset[str]:
    """Parse the bounded deployment allowlist once; every defect fails closed.

    Unset (None) means no chat permission at all. A set entry must be one
    canonical provider/model ID; wildcards, malformed, empty or duplicate
    entries and more than MAX_ALLOWLIST_MODELS entries are rejected so the
    server refuses to start rather than guessing a permission set.
    """
    if raw is None:
        return frozenset()
    entries = [part.strip() for part in raw.split(",")]
    if len(entries) > MAX_ALLOWLIST_MODELS:
        raise ValueError("POLZA_RELAY_ALLOWLIST_TOO_LARGE")
    allowlist: set[str] = set()
    for entry in entries:
        if not entry or not ALLOWLIST_ID.fullmatch(entry):
            raise ValueError("POLZA_RELAY_ALLOWLIST_INVALID")
        if entry in allowlist:
            raise ValueError("POLZA_RELAY_ALLOWLIST_DUPLICATE")
        allowlist.add(entry)
    return frozenset(allowlist)


def error(code: str) -> bytes:
    """One bounded sanitized error body; the client maps it to POLZA_<code>."""
    return json.dumps({"error": {"code": code}}, ensure_ascii=False).encode("utf-8")


class ChatBodyError(ValueError):
    def __init__(self, code: str, status: int = 400):
        self.code = code
        self.status = status
        super().__init__(code)


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def parse_chat_body(raw: bytes) -> dict[str, object]:
    """Parse the one supported positive request shape; reject everything else."""
    if len(raw) > MAX_REQUEST_BYTES:
        raise ChatBodyError("RELAY_BODY_TOO_LARGE", 413)
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
    except (ValueError, UnicodeDecodeError):
        raise ChatBodyError("RELAY_BODY_INVALID") from None
    if not isinstance(payload, dict) or set(payload) != {"model", "messages", "stream", "max_tokens"}:
        raise ChatBodyError("RELAY_BODY_INVALID")
    if payload["stream"] is not False:
        raise ChatBodyError("RELAY_STREAM_UNSUPPORTED")
    max_tokens = payload["max_tokens"]
    # bool is a JSON integer in Python, so exclude it explicitly.
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not MIN_MAX_TOKENS <= max_tokens <= MAX_MAX_TOKENS:
        raise ChatBodyError("RELAY_MAX_TOKENS_INVALID")
    model = payload["model"]
    if not isinstance(model, str) or not MODEL_ID.fullmatch(model) or model not in CHAT_MODEL_ALLOWLIST:
        raise ChatBodyError("RELAY_MODEL_UNKNOWN")
    messages = payload["messages"]
    if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_MESSAGES:
        raise ChatBodyError("RELAY_BODY_INVALID")
    for item in messages:
        if not isinstance(item, dict) or set(item) != {"role", "content"}:
            raise ChatBodyError("RELAY_BODY_INVALID")
        if item["role"] not in ALLOWED_ROLES:
            raise ChatBodyError("RELAY_BODY_INVALID")
        if not isinstance(item["content"], str) or len(item["content"]) > MAX_MESSAGE_CHARS:
            raise ChatBodyError("RELAY_BODY_INVALID")
    return payload


def forward(method: str, path: str, auth: str, body: bytes | None, deadline: float) -> tuple[int, bytes]:
    """One fixed-origin HTTPS round trip; never retried and never redirected."""
    if (method, path) not in {("GET", MODELS_PATH), ("POST", CHAT_PATH)}:
        raise ValueError("unapproved Polza request")
    if not KEY.fullmatch(auth):
        raise ValueError("unapproved Polza auth")
    if deadline - time.monotonic() <= 0:
        raise TimeoutError("RELAY_DEADLINE")
    conn = http.client.HTTPSConnection(HOST, PORT, context=TLS, timeout=min(CONNECT_TIMEOUT_SECONDS, deadline - time.monotonic()))
    try:
        headers = {"Accept": "application/json", "Accept-Encoding": "identity", "Authorization": auth}
        if method == "POST":
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        if conn.sock is not None:
            conn.sock.settimeout(max(0.001, deadline - time.monotonic()))
        resp = conn.getresponse()
        if resp.status != 200:
            code = UPSTREAM_STATUSES.get(resp.status, "RELAY_UPSTREAM_ERROR")
            return (resp.status if resp.status in UPSTREAM_STATUSES else 502), error(code)
        media = resp.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        encoding = (resp.getheader("Content-Encoding", "") or "").strip().lower()
        if media != "application/json" or encoding not in ("", "identity"):
            return 502, error("RELAY_UPSTREAM_ERROR")
        data = resp.read(MAX_RESPONSE_BYTES + 1)
        if len(data) > MAX_RESPONSE_BYTES:
            return 502, error("RELAY_UPSTREAM_ERROR")
        return 200, data
    finally:
        conn.close()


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

    def host_ok(self) -> bool:
        hosts = self.headers.get_all("Host") or []
        if len(hosts) == 1 and hosts[0].strip().lower() == EXPECTED_HOST:
            return True
        self.reply(400, error("RELAY_HOST_INVALID"))
        return False

    def auth_ok(self) -> str | None:
        keys = self.headers.get_all("Authorization") or []
        if len(keys) == 1 and KEY.fullmatch(keys[0]):
            return keys[0]
        self.reply(401, error("RELAY_UNAUTHORIZED"))
        return None

    def serve_upstream(self, method: str, path: str, auth: str, body: bytes | None, deadline: float) -> None:
        try:
            status, data = forward(method, path, auth, body, time.monotonic() + deadline)
        except TimeoutError:
            status, data = 504, error("RELAY_TIMEOUT")
        except (OSError, http.client.HTTPException, ValueError):
            status, data = 502, error("RELAY_UPSTREAM_ERROR")
        self.reply(status, data)

    def do_GET(self) -> None:
        if not self.host_ok():
            return
        if self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Content-Length") not in (None, ["0"]):
            self.reply(400, error("RELAY_BODY_INVALID"))
            return
        if self.path != MODELS_PATH:
            self.reply(403, error("RELAY_FORBIDDEN"))
            return
        auth = self.auth_ok()
        if auth is not None:
            self.serve_upstream("GET", self.path, auth, None, MODELS_DEADLINE_SECONDS)

    def do_POST(self) -> None:
        if not self.host_ok():
            return
        if self.headers.get_all("Transfer-Encoding"):
            self.reply(400, error("RELAY_TRANSFER_ENCODING_UNSUPPORTED"))
            return
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) != 1 or not lengths[0].isdigit():
            self.reply(400, error("RELAY_BODY_INVALID"))
            return
        if int(lengths[0]) > MAX_REQUEST_BYTES:
            self.reply(413, error("RELAY_BODY_TOO_LARGE"))
            return
        if self.path != CHAT_PATH:
            self.reply(403, error("RELAY_FORBIDDEN"))
            return
        auth = self.auth_ok()
        if auth is None:
            return
        raw = self.rfile.read(int(lengths[0]))
        if len(raw) != int(lengths[0]):
            self.reply(400, error("RELAY_BODY_INVALID"))
            return
        try:
            parse_chat_body(raw)
        except ChatBodyError as exc:
            self.reply(exc.status, error(exc.code))
            return
        self.serve_upstream("POST", self.path, auth, raw, CHAT_DEADLINE_SECONDS)

    def deny(self) -> None:
        self.reply(403, error("RELAY_FORBIDDEN"))

    do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = do_TRACE = do_CONNECT = deny


def main() -> None:
    import fcntl  # Linux-only entry point; contract tests run on Windows.

    global CHAT_MODEL_ALLOWLIST
    CHAT_MODEL_ALLOWLIST = parse_model_allowlist(os.environ.get(ALLOWLIST_ENV))
    root = SOCKET.parent.stat()
    if (root.st_uid, root.st_gid, stat.S_IMODE(root.st_mode)) != (DIR_UID, DIR_GID, DIR_MODE):
        raise SystemExit("Incorrect owner or permissions on the dedicated chat socket directory")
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