"""One fixed TLS exchange at a time; no proxy, redirect, retry or asset credentials."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import http.client
import re
import socket
import ssl
from threading import Timer
import time
from urllib.parse import urlsplit

MEDIA_HOST = "polza.ai"
ASSET_HOST = "s3.polza.ai"
MEDIA_PATH = "/api/v1/media"
JSON_LIMIT = 128 * 1024
ASSET_LIMIT = 16 * 1024 * 1024
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
_ID_PATH = re.compile(r"/api/v1/media/(?:aig_[A-Za-z0-9_-]{1,96}|gen_[0-9]{8,32})")
_VISIBLE_ASCII = re.compile(r"[\x21-\x7e]+")
TLS = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
TLS.load_default_certs()
TLS.minimum_version = ssl.TLSVersion.TLSv1_2


@dataclass(frozen=True)
class Wire:
    status: int
    mime: str
    body: bytes


def exchange(*, method, target, authorization=None, body=None, expires=None) -> Wire:
    """The asset hop is separate and never accepts an Authorization argument."""
    if method == "ASSET":
        parts = urlsplit(target)
        if (parts.scheme or parts.netloc or not parts.path.startswith("/f/") or parts.fragment
                or authorization is not None or body is not None or not _VISIBLE_ASCII.fullmatch(target)
                or len(target) > 2048):
            raise ValueError("invalid asset target")
        return _https(ASSET_HOST, "GET", target, IMAGE_TYPES, ASSET_LIMIT, 22, None, None, None)
    submit = method == "POST" and target == MEDIA_PATH and isinstance(body, bytes) and expires is not None
    poll = method == "GET" and _ID_PATH.fullmatch(target) and body is None and expires is None
    if not (submit or poll) or not authorization:
        raise ValueError("invalid media target")
    return _https(MEDIA_HOST, method, target, {"application/json"}, JSON_LIMIT, 11, authorization, body, expires)


def _https(host, method, target, types, cap, seconds, auth, body, expires):
    now = time.monotonic()
    deadline = now + seconds
    if expires is not None:
        deadline = min(deadline, now + (expires - datetime.now(timezone.utc)).total_seconds())
    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("relay deadline")
        return left

    headers = {"Accept": ", ".join(sorted(types)), "Accept-Encoding": "identity", "Connection": "close"}
    if auth is not None:
        headers["Authorization"] = auth
    if body is not None:
        headers["Content-Type"] = "application/json"

    conn = http.client.HTTPSConnection(host, 443, timeout=min(5.0, remaining()), context=TLS)
    response, sock, watchdog = None, None, None
    try:
        conn.connect()
        sock = conn.sock
        if sock is None:
            raise OSError("TLS connection missing")
        # Abort even if upstream drip-feeds headers within per-socket idle timeouts.
        def abort():
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        watchdog = Timer(remaining(), abort)
        watchdog.daemon = True
        watchdog.start()
        # Recheck expiry after DNS + TLS and immediately before sending the paid request.
        sock.settimeout(remaining())
        if expires is not None and datetime.now(timezone.utc) >= expires:
            raise TimeoutError("activation expired before send")
        conn.request(method, target, body=body, headers=headers)
        sock.settimeout(remaining())
        response = conn.getresponse()
        if response.status not in ({200, 201} if method == "POST" else {200}):
            return Wire(response.status, "", b"")  # No raw provider error or redirect forwarded.
        mime = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        length = response.length
        if (mime not in types or response.getheader("Content-Encoding", "identity").lower() != "identity"
                or length is not None and not 0 < length <= cap):
            raise ValueError("invalid upstream response")
        limit = length if length is not None else cap + 1
        output = bytearray()
        while len(output) < limit:
            sock.settimeout(remaining())
            chunk = response.read1(min(65536, limit - len(output)))
            if not chunk:
                break
            output.extend(chunk)
        remaining()
        if not 0 < len(output) <= cap or (length is not None and len(output) != length):
            raise ValueError("invalid upstream length")
        return Wire(response.status, mime, bytes(output))
    finally:
        if watchdog is not None:
            watchdog.cancel()
        if response is not None:
            response.close()
        if sock is not None:
            sock.close()
        conn.close()
