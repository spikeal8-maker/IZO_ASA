"""Dedicated fixed-origin Polza image media relay (not deployed by this draft)."""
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
from urllib.parse import unquote, urlsplit

HOST = "polza.ai"
LOCAL_HOST = "polza-image-relay.invalid"
PATH = "/api/v1/media"
ARTIFACT = "/artifact/"
CDN_HOST = "s3.polza.ai"
MAX_IMAGE = 16 * 1024 * 1024
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp"}
SOCKET = Path("/run/izo-polza-image/polza-image.sock")
UID, GID = 10012, 10001
MODEL = "bytedance/seedream-4"
NANO_BANANA = "google/gemini-2.5-flash-image"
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


def validate_body(raw: bytes) -> None:
    if not raw or len(raw) > MAX_BODY:
        raise ValueError("bad size")
    root = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(root, dict) or set(root) != {"model", "input", "async"} or root["async"] is not True:
        raise ValueError("bad shape")
    inp, model = root["input"], root["model"]
    fields = {"prompt", "aspect_ratio"}
    if model == MODEL:
        fields.add("image_resolution")
    elif model != NANO_BANANA:
        raise ValueError("bad model or input")
    if (not isinstance(inp, dict) or set(inp) != fields or inp["aspect_ratio"] != "1:1"
            or (model == MODEL and inp["image_resolution"] != "1K")):
        raise ValueError("bad model or input")
    prompt = inp["prompt"]
    if type(prompt) is not str or not prompt.strip() or len(prompt) > 1200 or CONTROL.search(prompt):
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
        if response.status not in ({200, 201} if method == "POST" else {200}):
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


def image_target(payload: bytes, supplier_id: str) -> str:
    row = json.loads(payload, object_pairs_hook=_unique)
    if (not isinstance(row, dict) or row.get("object") != "media.generation" or row.get("id") != supplier_id
            or row.get("model") not in (MODEL, NANO_BANANA) or row.get("status") != "completed"):
        raise ValueError("unverified image record")
    data = row.get("data")
    if isinstance(data, list) and len(data) == 1:
        data = data[0]
    if not isinstance(data, dict):
        raise ValueError("unverified image record")
    value = data.get("url")
    if type(value) is not str or not value.isascii() or not 1 <= len(value) <= 2048 or any(c.isspace() for c in value) or CONTROL.search(value) or "\\" in value:
        raise ValueError("unverified image URL")
    url = urlsplit(value)
    if url.scheme != "https" or url.netloc != CDN_HOST or url.fragment or not url.path.startswith("/f/") or url.path == "/f/":
        raise ValueError("unverified image URL")
    decoded = unquote(url.path, errors="strict")
    if any(part in {"", ".", ".."} for part in decoded[1:].split("/")) or any(c in decoded for c in ("%", "\\")) or CONTROL.search(decoded):
        raise ValueError("unverified image URL")
    return url.path + ("?" + url.query if url.query else "")


def get_image(supplier_id: str, auth: str) -> tuple[int, bytes, str]:
    """Only status-proven CDN paths; the auth never reaches the image CDN."""
    status, payload = forward("GET", PATH + "/" + supplier_id, auth, None)
    if status != 200:
        return status, payload, "application/json"
    conn = http.client.HTTPSConnection(CDN_HOST, 443, timeout=5.0, context=TLS)
    response = None
    sock = None
    try:
        path = image_target(payload, supplier_id)
        deadline = time.monotonic() + 22.0
        conn.request("GET", path, headers={"Accept": ", ".join(sorted(IMAGE_TYPES)), "Accept-Encoding": "identity", "Connection": "close"})
        sock = conn.sock
        if sock is None:
            raise OSError("no image connection")
        response = conn.getresponse()
        content = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        if (response.status != 200 or content not in IMAGE_TYPES or response.getheader("Content-Encoding", "identity").lower() != "identity"
                or response.length is not None and not 0 < response.length <= MAX_IMAGE):
            raise ValueError("image rejected")
        size = response.length
        buf = bytearray()
        while len(buf) < (MAX_IMAGE + 1 if size is None else size):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("image deadline")
            sock.settimeout(remaining)
            part = response.read1(min(65536, (MAX_IMAGE + 1 if size is None else size) - len(buf)))
            if not part:
                break
            buf.extend(part)
        if not buf or len(buf) > MAX_IMAGE or (size is not None and len(buf) != size):
            raise ValueError("image size")
        return 200, bytes(buf), content
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        return 502, error("RELAY_IMAGE_UNAVAILABLE"), "application/json"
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
            return self.reply(204, b"") if self.enabled else self.reply(503, error("RELAY_SUBMIT_DISABLED"))
        if not self.enabled or not allowed_path(self.command, self.path):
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
        image_id = artifact_id(self.command, self.path)
        if image_id is not None:
            return self.reply(*get_image(image_id, auth[0]))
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
        raise SystemExit("POLZA_IMAGE_SOCKET_DIR_INVALID")
    if SOCKET.exists() or SOCKET.is_symlink():
        previous = SOCKET.lstat()
        if not stat.S_ISSOCK(previous.st_mode) or previous.st_uid != UID:
            raise SystemExit("POLZA_IMAGE_SOCKET_PATH_INVALID")
        SOCKET.unlink()
    Handler.enabled = os.getenv("POLZA_IMAGE_RELAY_ENABLE") == "1"
    os.umask(0o117)
    with Server(str(SOCKET), Handler) as server:
        SOCKET.chmod(0o660)
        server.serve_forever()


if __name__ == "__main__":
    main()
