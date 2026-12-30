"""Dedicated fixed-origin Polza video media relay (not deployed by this)."""
from __future__ import annotations

import http.client
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import socketserver
import ssl
import stat
import time
from decimal import Decimal
from urllib.parse import urlsplit

HOST = "polza.ai"
LOCAL_HOST = "polza-video-relay.invalid"
PATH = "/api/v1/media"
ARTIFACT = "/artifact/"
CDN_HOST = "s3.polza.ai"
MAX_VIDEO = 16 * 1024 * 1024
VIDEO_TYPES = {"video/mp4"}
SOCKET = Path("/run/izo-polza-video/polza-video.sock")
UID, GID = 10013, 10001
MODEL = "grok-imagine-video-1-5"
PROFILE_PROVIDER = {"only": ["mie"], "allow_fallbacks": False, "max_price": {"request": Decimal("3.5")}}
ARTIFACT_PATH = re.compile(r"/f/(?:[A-Za-z0-9_-]+/){1,7}[A-Za-z0-9_-]+\.mp4\Z")
RUB = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,8})?\Z")
ID = re.compile(r"(?:aig_[A-Za-z0-9_-]{1,96}|gen_[0-9]{8,32})\Z")
KEY = re.compile(r"Bearer pza_[A-Za-z0-9_-]{8,508}\Z")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
MAX_BODY = 8192
MAX_RESPONSE = 128 * 1024
TOTAL_SECONDS = 12.0
TLS = ssl.create_default_context()
PROVIDER_ERRORS = {
    400: "RELAY_PROVIDER_BAD_REQUEST", 401: "RELAY_PROVIDER_UNAUTHORIZED",
    402: "RELAY_PROVIDER_PAYMENT_REQUIRED", 403: "RELAY_PROVIDER_FORBIDDEN",
    404: "RELAY_PROVIDER_NOT_FOUND", 429: "RELAY_PROVIDER_RATE_LIMITED",
}


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate key")
    return result


def artifact_id(method: str, path: str) -> str | None:
    candidate = path[len(ARTIFACT):] if path.startswith(ARTIFACT) else ""
    return candidate if method == "GET" and ID.fullmatch(candidate) else None


def allowed_path(method: str, path: str) -> bool:
    if method == "POST":
        return path == PATH
    return ((method == "GET" and path.startswith(PATH + "/") and ID.fullmatch(path[len(PATH) + 1:]) is not None)
            or artifact_id(method, path) is not None)


def _bad_constant(_):
    raise ValueError("nonfinite")


def validate_body(raw: bytes) -> None:
    if not raw or len(raw) > MAX_BODY:
        raise ValueError("bad size")
    root = json.loads(raw.decode("utf-8"), parse_float=Decimal, parse_constant=_bad_constant, object_pairs_hook=_unique)
    if not isinstance(root, dict) or set(root) != {"model", "input", "async", "provider"} or root["async"] is not True:
        raise ValueError("bad shape")
    provider = root["provider"]
    if not isinstance(provider, dict) or not isinstance(provider.get("max_price"), dict):
        raise ValueError("bad provider profile")
    cap = provider["max_price"].get("request")
    if (type(cap) is not Decimal or not cap.is_finite() or not 0 < cap <= PROFILE_PROVIDER["max_price"]["request"]
            or cap.as_tuple().exponent < -8 or provider.get("allow_fallbacks") is not False
            or provider != {**PROFILE_PROVIDER, "max_price": {"request": cap}}):
        raise ValueError("bad provider profile")
    inp = root["input"]
    if (root["model"] != MODEL or not isinstance(inp, dict)
            or set(inp) != {"prompt", "aspect_ratio", "resolution", "duration"}
            or inp["aspect_ratio"] != "16:9" or inp["resolution"] != "480p"
            or type(inp["duration"]) is not int or inp["duration"] != 1):
        raise ValueError("bad model or input")
    prompt = inp["prompt"]
    if type(prompt) is not str or prompt != prompt.strip() or not prompt or len(prompt) > 1200 or CONTROL.search(prompt):
        raise ValueError("bad prompt")


def forward(method: str, path: str, auth: str, body: bytes | None) -> tuple[int, bytes]:
    """One direct HTTPS exchange, no redirect or retry. Never log upstream output."""
    deadline = time.monotonic() + TOTAL_SECONDS
    conn = http.client.HTTPSConnection(HOST, 443, timeout=5.0, context=TLS)
    response = None
    sock = None
    try:
        conn.request(method, path, body=body, headers={
            "Authorization": auth, "Accept": "application/json", "Content-Type": "application/json",
            "Accept-Encoding": "identity", "Connection": "close",
        })
        sock = conn.sock
        if sock is None:
            raise OSError("no upstream connection")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("media deadline")
        sock.settimeout(remaining)
        response = conn.getresponse()
        if response.status not in ({200, 201, 202} if method == "POST" else {200}):
            status = response.status if response.status in PROVIDER_ERRORS else 502
            return status, error(PROVIDER_ERRORS.get(status, "RELAY_UPSTREAM_UNKNOWN"))
        media = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        if (media != "application/json" or response.getheader("Content-Encoding", "identity").lower() != "identity"
                or (response.length is not None and response.length > MAX_RESPONSE)):
            return 502, error("RELAY_INVALID_UPSTREAM")
        length = response.length
        data = bytearray()
        max_read = MAX_RESPONSE + 1 if length is None else length
        while len(data) < max_read:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("media deadline")
            sock.settimeout(remaining)
            part = response.read1(min(16384, max_read - len(data)))
            if not part:
                break
            data.extend(part)
        if time.monotonic() >= deadline:
            raise TimeoutError("media deadline")
        if not data or len(data) > MAX_RESPONSE or (length is not None and len(data) != length):
            return 502, error("RELAY_INVALID_UPSTREAM")
        return response.status, bytes(data)
    except TimeoutError:
        return 504, error("RELAY_UPSTREAM_TIMEOUT")
    except (OSError, http.client.HTTPException, ValueError):
        return 502, error("RELAY_UPSTREAM_UNKNOWN")
    finally:
        if response is not None:
            response.close()
        if sock is not None:
            sock.close()
        conn.close()


def video_target(payload: bytes, supplier_id: str) -> str:
    row = json.loads(payload, parse_float=Decimal, parse_int=Decimal,
                     parse_constant=_bad_constant, object_pairs_hook=_unique)
    if (not isinstance(row, dict) or row.get("object") != "media.generation" or row.get("id") != supplier_id
            or row.get("model") != MODEL or row.get("status") != "completed"):
        raise ValueError("unverified video record")
    usage = row.get("usage")
    cost = usage.get("cost_rub") if isinstance(usage, dict) else None
    if isinstance(cost, str) and RUB.fullmatch(cost):
        cost = Decimal(cost)
    if type(cost) is not Decimal or not cost.is_finite() or not 0 < cost <= Decimal("3.5") or cost.as_tuple().exponent < -8:
        raise ValueError("unverified native video cost")
    data = row.get("data")
    if isinstance(data, list) and len(data) == 1:
        data = data[0]
    value = data.get("url") if isinstance(data, dict) else None
    if (type(value) is not str or not value.isascii() or not 1 <= len(value) <= 2048
            or any(ord(c) < 33 or ord(c) > 126 for c in value) or "\\" in value):
        raise ValueError("unverified video URL")
    url = urlsplit(value)
    if url.scheme != "https" or url.netloc != CDN_HOST or url.fragment or not ARTIFACT_PATH.fullmatch(url.path):
        raise ValueError("unverified video URL")
    return url.path + ("?" + url.query if url.query else "")


def get_video(supplier_id: str, auth: str) -> tuple[int, bytes, str]:
    """Only status-proven CDN paths; the auth never reaches the video CDN."""
    status, payload = forward("GET", PATH + "/" + supplier_id, auth, None)
    if status != 200:
        return status, payload, "application/json"
    conn = http.client.HTTPSConnection(CDN_HOST, 443, timeout=5.0, context=TLS)
    response = None
    sock = None
    try:
        path = video_target(payload, supplier_id)
        deadline = time.monotonic() + 22.0
        conn.request("GET", path, headers={"Accept": ", ".join(sorted(VIDEO_TYPES)), "Accept-Encoding": "identity", "Connection": "close"})
        sock = conn.sock
        if sock is None:
            raise OSError("no video connection")
        response = conn.getresponse()
        content = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        if (response.status != 200 or content not in VIDEO_TYPES or response.getheader("Content-Encoding", "identity").lower() != "identity"
                or response.length is not None and not 0 < response.length <= MAX_VIDEO):
            raise ValueError("video rejected")
        size = response.length
        buf = bytearray()
        while len(buf) < (MAX_VIDEO + 1 if size is None else size):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("video deadline")
            sock.settimeout(remaining)
            part = response.read1(min(65536, (MAX_VIDEO + 1 if size is None else size) - len(buf)))
            if not part:
                break
            buf.extend(part)
        if not buf or len(buf) > MAX_VIDEO or (size is not None and len(buf) != size):
            raise ValueError("video size")
        return 200, bytes(buf), content
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        return 502, error("RELAY_VIDEO_UNAVAILABLE"), "application/json"
    finally:
        if response is not None:
            response.close()
        if sock is not None:
            sock.close()
        conn.close()


def error(code: str) -> bytes:
    return json.dumps({"error": {"code": code}}).encode("ascii")


class Handler(BaseHTTPRequestHandler):
    enabled = False
    submit_enabled = False

    def log_message(self, *_):
        return

    def reply(self, status: int, data: bytes, content_type: str = "application/json"):
        self.send_response_only(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        self.reply(code, error("RELAY_REQUEST_INVALID"))

    def dispatch(self):
        if self.request_version not in {"HTTP/1.0", "HTTP/1.1"} or self.headers.get_all("Host") != [LOCAL_HOST]:
            return self.reply(400, error("RELAY_HOST_INVALID"))
        if self.command == "GET" and self.path == "/healthz":
            return self.reply(200, b'{"ok":true}')
        if self.command == "GET" and self.path == "/readyz":
            return self.reply(204, b"") if self.enabled and self.submit_enabled else self.reply(503, error("RELAY_SUBMIT_DISABLED"))
        if (not self.enabled or not allowed_path(self.command, self.path)
                or (self.command == "POST" and not self.submit_enabled)):
            return self.reply(403, error("RELAY_PATH_FORBIDDEN"))
        if any(self.headers.get_all(h) for h in ("Transfer-Encoding", "Cookie", "Proxy-Authorization")):
            return self.reply(400, error("RELAY_FRAMING_INVALID"))
        auth = self.headers.get_all("Authorization") or []
        if len(auth) != 1 or not KEY.fullmatch(auth[0]):
            return self.reply(401, error("RELAY_UNAUTHORIZED"))
        raw_len = self.headers.get_all("Content-Length") or []
        body = None
        if self.command == "POST":
            if self.headers.get_all("Content-Type") != ["application/json"] or len(raw_len) != 1:
                return self.reply(400, error("RELAY_FRAMING_INVALID"))
            if not re.fullmatch(r"[1-9][0-9]{0,3}", raw_len[0]) or int(raw_len[0]) > MAX_BODY:
                return self.reply(413, error("RELAY_BODY_TOO_LARGE"))
            try:
                length = int(raw_len[0])
                chunks = bytearray()
                deadline = time.monotonic() + 5.0
                while len(chunks) < length:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("request body deadline")
                    self.connection.settimeout(remaining)
                    part = self.rfile.read1(length - len(chunks))
                    if not part:
                        raise ValueError("truncated")
                    chunks.extend(part)
                body = bytes(chunks)
                validate_body(body)
            except (OSError, ValueError, RecursionError):
                return self.reply(400, error("RELAY_BODY_INVALID"))
        elif raw_len not in ([], ["0"]):
            return self.reply(400, error("RELAY_FRAMING_INVALID"))
        video_id = artifact_id(self.command, self.path)
        if video_id is not None:
            return self.reply(*get_video(video_id, auth[0]))
        status, data = forward(self.command, self.path, auth[0], body)
        return self.reply(status, data)

    do_GET = dispatch
    do_POST = dispatch


class Server(getattr(socketserver, "UnixStreamServer", socketserver.TCPServer)):
    request_queue_size = 8

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(5.0)
        return conn, addr

    def handle_error(self, request, client_address):
        return


def main():
    directory = SOCKET.parent.lstat()
    if not stat.S_ISDIR(directory.st_mode) or (directory.st_uid, directory.st_gid, stat.S_IMODE(directory.st_mode)) != (UID, GID, 0o750):
        raise SystemExit("POLZA_VIDEO_SOCKET_DIR_INVALID")
    if SOCKET.exists() or SOCKET.is_symlink():
        previous = SOCKET.lstat()
        if not stat.S_ISSOCK(previous.st_mode) or previous.st_uid != UID:
            raise SystemExit("POLZA_VIDEO_SOCKET_PATH_INVALID")
        SOCKET.unlink()
    Handler.enabled = os.getenv("POLZA_VIDEO_RELAY_ENABLE") == "1"
    Handler.submit_enabled = os.getenv("POLZA_VIDEO_RELAY_SUBMIT_ENABLE") == "1"
    os.umask(0o117)
    with Server(str(SOCKET), Handler) as server:
        SOCKET.chmod(0o660)
        server.serve_forever()


if __name__ == "__main__":
    main()
