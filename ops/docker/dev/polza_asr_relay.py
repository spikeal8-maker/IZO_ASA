
"""Fixed-operation Polza ASR Unix-socket relay. Never accepts general proxy traffic."""
from __future__ import annotations

from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
import errno
import http.client
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import socketserver
import ssl
import stat
import time

HOST = "polza.ai"
WIRE_HOST = "polza-asr-relay.invalid"
PATH = "/api/v1/audio/transcriptions"
SOCKET = Path("/run/izo-polza-asr/polza-asr.sock")
RELAY_UID, APP_GID = 10008, 10001
MAX_AUDIO = 8 * 1024 * 1024
MAX_MULTIPART = MAX_AUDIO + 4096
MAX_REPLY = 128 * 1024
MODELS = frozenset({"ai-sage/gigaam-v3", "openai/whisper-large-v3-turbo"})
KEY = re.compile(r"Bearer pza_[A-Za-z0-9_-]{8,508}", re.ASCII)
CTYPE = re.compile(r"multipart/form-data; boundary=[0-9a-f]{32}", re.ASCII)
TLS = ssl.create_default_context()


def permitted_models(raw: str) -> frozenset[str]:
    parts = raw.split(",")
    allowed = frozenset(parts)
    if len(allowed) != len(parts) or not allowed or not allowed <= MODELS:
        raise ValueError("ASR_RELAY_MODEL_CONFIGURATION_INVALID")
    return allowed


def parse_multipart(raw: bytes, content_type: str, allowlist: frozenset[str]) -> tuple[str, str, bytes]:
    if not CTYPE.fullmatch(content_type):
        raise ValueError("ASR_RELAY_INVALID_CONTENT_TYPE")
    envelope = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: " + content_type.encode("ascii") + b"\r\n\r\n" + raw
    )
    if envelope.defects or not envelope.is_multipart() or envelope.preamble or envelope.epilogue:
        raise ValueError("ASR_RELAY_INVALID_MULTIPART")
    values: dict[str, bytes] = {}
    for part in envelope.iter_parts():
        if part.defects or part.is_multipart() or any(getattr(h, 'defects', ()) for h in part.values()):
            raise ValueError("ASR_RELAY_INVALID_MULTIPART")
        names = [name.lower() for name, _ in part.items()]
        name = part.get_param("name", header="content-disposition")
        if (part.get_content_disposition() != "form-data" or name not in ("model", "language", "file")
                or name in values or len(set(names)) != len(names)
                or set(names) - {"content-disposition", "content-type"}):
            raise ValueError("ASR_RELAY_INVALID_FIELD")
        value = part.get_payload(decode=True)
        if not isinstance(value, bytes):
            raise ValueError("ASR_RELAY_INVALID_FIELD")
        if name == "file":
            if (part.get_filename() != "recording.wav" or part.get_content_type() != "audio/wav"
                    or not 44 <= len(value) <= MAX_AUDIO or value[:4] != b"RIFF" or value[8:12] != b"WAVE"):
                raise ValueError("ASR_RELAY_INVALID_AUDIO")
        elif len(value) > 200 or part.get_filename() is not None:
            raise ValueError("ASR_RELAY_INVALID_FIELD")
        values[name] = value
    if set(values) != {"file", "language", "model"} or values["language"] not in (b"ru", b"en"):
        raise ValueError("ASR_RELAY_INVALID_FIELDS")
    model = values["model"].decode("ascii")
    if model not in allowlist:
        raise PermissionError("ASR_RELAY_MODEL_NOT_ALLOWED")
    return model, values["language"].decode("ascii"), values["file"]


def canonical_multipart(model: str, language: str, audio: bytes) -> tuple[str, bytes]:
    """The vendor sees canonical form, not untrusted multipart headers."""
    boundary = secrets.token_hex(16)
    delimiter = ("--" + boundary).encode("ascii")
    plain = b"".join(
        delimiter + b'\r\nContent-Disposition: form-data; name="' + name + b'"\r\n\r\n'
        + value.encode("ascii") + b"\r\n"
        for name, value in ((b"model", model), (b"language", language))
    )
    body = (plain + delimiter + b'\r\nContent-Disposition: form-data; name="file"; filename="recording.wav"'
            + b"\r\nContent-Type: audio/wav\r\n\r\n" + audio + b"\r\n" + delimiter + b"--\r\n")
    return "multipart/form-data; boundary=" + boundary, body


def fetch_upstream(auth: str, content_type: str, body: bytes) -> tuple[int, bytes]:
    """Never echoes credentials, arbitrary vendor errors or downstream metadata."""
    deadline = time.monotonic() + 55
    conn = http.client.HTTPSConnection(HOST, 443, timeout=5, context=TLS)
    try:
        conn.request("POST", PATH, body=body, headers={
            "Authorization": auth, "Content-Type": content_type,
            "Accept": "application/json", "Accept-Encoding": "identity",
        })
        response = conn.getresponse()
        if response.status != 200:
            return (response.status if response.status in (401, 402, 403, 429) else 502), b""
        if any(part.strip().lower() not in ("", "identity") for part in response.getheader("Content-Encoding", "").split(",")):
            return 502, b""
        out = bytearray()
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return 504, b""
            if conn.sock is not None:
                conn.sock.settimeout(min(5, left))
            chunk = response.read1(min(8192, MAX_REPLY - len(out) + 1))
            if not chunk:
                break
            if len(out) + len(chunk) > MAX_REPLY:
                return 502, b""
            out.extend(chunk)
        data = json.loads(out)
        text = data.get("text") if isinstance(data, dict) else None
        if not isinstance(text, str) or not text.strip():
            return 502, b""
        return 200, json.dumps({"text": text.strip()[:2000]}, ensure_ascii=False).encode("utf-8")
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return 502, b""
    finally:
        conn.close()


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(4)

    def log_message(self, _format, *_args):
        return

    def send_error(self, code, message=None, explain=None):
        self.respond(code, b'{"error":{"code":"ASR_RELAY_REQUEST_REJECTED"}}')

    def respond(self, code: int, payload: bytes):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):  # noqa: N802
        if self.path != "/healthz" or self.one("Host") != WIRE_HOST:
            self.send_error(404)
            return
        self.respond(200, b'{"ok":true}')

    def do_POST(self):  # noqa: N802
        try:
            self.connection.settimeout(4)
            self.handle_transcription()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return

    def one(self, name):
        values = self.headers.get_all(name, [])
        return values[0] if len(values) == 1 else ""

    def handle_transcription(self):
        if self.path != PATH or self.one("Host") != WIRE_HOST:
            self.send_error(404)
            return
        auth, content_type = self.one("Authorization"), self.one("Content-Type")
        if not KEY.fullmatch(auth):
            self.send_error(401)
            return
        if self.headers.get_all("Transfer-Encoding") or not CTYPE.fullmatch(content_type):
            self.send_error(415)
            return
        length = self.one("Content-Length")
        if not re.fullmatch(r"[1-9][0-9]{0,8}", length):
            self.send_error(400)
            return
        promised = int(length)
        if promised > MAX_MULTIPART:
            self.send_error(413)
            return
        received = bytearray()
        deadline = time.monotonic() + 8
        while len(received) < promised:
            left = deadline - time.monotonic()
            if left <= 0:
                self.send_error(408)
                return
            self.connection.settimeout(min(4, left))
            chunk = self.rfile.read1(min(65536, promised - len(received)))
            if not chunk:
                self.send_error(400)
                return
            received.extend(chunk)
        try:
            model, language, audio = parse_multipart(bytes(received), content_type, self.server.allowed_models)
        except PermissionError:
            self.send_error(403)
            return
        except (ValueError, TypeError, RecursionError):
            self.send_error(422)
            return
        outgoing_type, clean = canonical_multipart(model, language, audio)
        code, result = fetch_upstream(auth, outgoing_type, clean)
        if code != 200:
            self.send_error(code)
            return
        self.respond(200, result)


@contextmanager
def _socket_lifetime_lock(parent: Path):
    # The app can connect but cannot write this relay-owned directory.
    import fcntl

    fd = os.open(parent / ".relay.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        lock = os.fstat(fd)
        if (not stat.S_ISREG(lock.st_mode) or lock.st_uid != RELAY_UID or lock.st_gid != APP_GID
                or lock.st_nlink != 1 or stat.S_IMODE(lock.st_mode) != 0o600):
            raise ValueError("ASR_RELAY_INVALID_LOCK")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _remove_stale_socket(path: Path):
    try:
        old = path.lstat()
    except FileNotFoundError:
        return
    if (not stat.S_ISSOCK(old.st_mode) or old.st_uid != RELAY_UID or old.st_gid != APP_GID
            or stat.S_IMODE(old.st_mode) != 0o660):
        raise ValueError("ASR_RELAY_SOCKET_UNEXPECTED")
    with socket.socket(socket.AF_UNIX) as probe:
        probe.settimeout(1)
        try:
            probe.connect(str(path))
        except OSError as exc:
            if exc.errno != errno.ECONNREFUSED:
                raise
        else:
            raise ValueError("ASR_RELAY_SOCKET_IN_USE")
    now = path.lstat()
    if (now.st_dev, now.st_ino, now.st_mode, now.st_uid, now.st_gid) != (
        old.st_dev, old.st_ino, old.st_mode, old.st_uid, old.st_gid
    ):
        raise ValueError("ASR_RELAY_SOCKET_CHANGED")
    path.unlink()


def main():
    allowed = permitted_models(os.environ.get("POLZA_ASR_RELAY_MODELS", ""))
    parent = SOCKET.parent
    actor = parent.lstat()
    if (not stat.S_ISDIR(actor.st_mode) or actor.st_uid != RELAY_UID or actor.st_gid != APP_GID
            or stat.S_IMODE(actor.st_mode) != 0o750 or os.getuid() != RELAY_UID or os.getgid() != APP_GID):
        raise ValueError("ASR_RELAY_INVALID_SOCKET_DIRECTORY")
    with _socket_lifetime_lock(parent):
        _remove_stale_socket(SOCKET)
        socket_identity = None
        def stop(_signal, _frame):
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, stop)
        old_mask = os.umask(0o117)
        try:
            with socketserver.UnixStreamServer(str(SOCKET), Handler) as server:
                identity = SOCKET.lstat()
                socket_identity = (identity.st_dev, identity.st_ino)
                server.allowed_models = allowed
                os.chmod(SOCKET, 0o660)
                server.serve_forever()
        finally:
            os.umask(old_mask)
            try:
                identity = SOCKET.lstat()
            except FileNotFoundError:
                pass
            else:
                if (stat.S_ISSOCK(identity.st_mode) and identity.st_uid == RELAY_UID
                        and (identity.st_dev, identity.st_ino) == socket_identity):
                    SOCKET.unlink()


if __name__ == "__main__":
    main()
