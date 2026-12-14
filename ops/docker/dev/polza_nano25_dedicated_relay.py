"""Default-off, one-activation Nano 2.5 Unix sidecar. No other routing surface."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

if __package__:
    from . import polza_nano25_media_policy as policy, polza_nano25_tls as wire
    from .polza_image_relay import Handler as BaseHandler, Server as UnixServer, error, image_target
else:  # Standalone entrypoint with the four source files mounted together.
    import polza_nano25_media_policy as policy
    import polza_nano25_tls as wire
    from polza_image_relay import Handler as BaseHandler, Server as UnixServer, error, image_target

SOCKET = Path("/run/izo-polza-nano25/polza-nano25.sock")
STATE_DIR = Path("/var/lib/izo-polza-nano25")
UID, GID = 10012, 10001
_MAX_POST = 8192
_KEY = re.compile(r"Bearer pza_[A-Za-z0-9_-]{8,508}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_JOB = re.compile(r"job_[0-9]{8}_[0-9]{6}_[0-9a-f]{6,32}\Z")
_AMOUNT = re.compile(r"(?:0|[1-9][0-9]?)(?:\.[0-9]{1,2})?\Z")
_SIZE = re.compile(r"[1-9][0-9]{0,3}\Z")
_STATES = {"pending", "processing", "completed", "failed"}
_ARTIFACT = "/artifact/"


@dataclass(frozen=True)
class Approval:
    job_id: str
    cap: Decimal
    prompt_sha: str
    bearer_sha: str
    expires: datetime

    def __post_init__(self):
        if (not _JOB.fullmatch(self.job_id) or not _SHA.fullmatch(self.prompt_sha)
                or not _SHA.fullmatch(self.bearer_sha) or self.expires.utcoffset() != timedelta(0)
                or not self.cap.is_finite() or not 0 < self.cap <= 10 or self.cap.as_tuple().exponent < -2):
            raise ValueError("invalid approval")

    @property
    def fingerprint(self):
        return sha256(json.dumps([self.job_id, format(self.cap.normalize(),"f"), self.prompt_sha,
                                  self.bearer_sha, self.expires.isoformat()],separators=(",",":")).encode("ascii")).hexdigest()


class _Reject(ValueError):
    def __init__(self, status, public_code):
        self.status = status
        self.public_code = public_code


class AttemptRelay:
    """Durably claim once before TLS. The only injected seam is a hermetic test exchange."""

    def __init__(self, approval, db_file, *, upstream=wire.exchange, clock=lambda: datetime.now(timezone.utc)):
        if approval.expires > clock() + timedelta(minutes=5):
            raise ValueError("approval deadline too far")
        self.approval, self._upstream, self._clock = approval, upstream, clock
        self._db_file = Path(db_file)
        with closing(self._db()) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS attempt (
                job TEXT PRIMARY KEY, approval_sha TEXT NOT NULL, body_sha TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('dispatching','unknown','acknowledged')),
                supplier_id TEXT UNIQUE
            )""")

    def _db(self):
        db = sqlite3.connect(self._db_file, isolation_level=None, timeout=2)
        db.execute("PRAGMA synchronous=FULL")
        return db

    def _active(self):
        now = self._clock()
        return now < self.approval.expires <= now + timedelta(minutes=5)

    def ready(self):
        with closing(self._db()) as conn:
            row = conn.execute("SELECT approval_sha FROM attempt WHERE job=?", (self.approval.job_id,)).fetchone()
        return self._active() if row is None else row[0] == self.approval.fingerprint

    def _auth(self, authorization):
        if (type(authorization) is not str or not _KEY.fullmatch(authorization)
                or not hmac.compare_digest(sha256(authorization.encode("ascii")).hexdigest(), self.approval.bearer_sha)):
            raise _Reject(401, "RELAY_UNAUTHORIZED")

    def _claim(self, body):
        with closing(self._db()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            present = conn.execute("SELECT 1 FROM attempt WHERE job=?", (self.approval.job_id,)).fetchone()
            if present:
                raise _Reject(409, "RELAY_ATTEMPT_ALREADY_CLAIMED")
            if not self._active():
                raise _Reject(403, "RELAY_APPROVAL_EXPIRED")
            conn.execute("INSERT INTO attempt VALUES (?,?,?,'dispatching',NULL)",
                         (self.approval.job_id,self.approval.fingerprint,sha256(body).hexdigest()))
            conn.commit()

    def _settle(self, state, sid=None):
        with closing(self._db()) as conn:
            row = conn.execute("""UPDATE attempt SET state=?,supplier_id=?
                   WHERE job=? AND approval_sha=? AND state='dispatching'""",
                   (state,sid,self.approval.job_id,self.approval.fingerprint))
        if row.rowcount != 1:
            raise ValueError("attempt mismatch")

    def submit(self, authorization, body):
        self._auth(authorization)
        policy.validate_nano25_post(body, approved_rub=self.approval.cap)
        prompt = json.loads(body)["input"]["prompt"].encode("utf-8", "strict")
        if not hmac.compare_digest(sha256(prompt).hexdigest(), self.approval.prompt_sha):
            raise _Reject(403, "RELAY_BODY_INVALID")
        self._claim(body)
        try:
            if not self._active():
                raise TimeoutError("approval expired")
            reply = self._upstream(method="POST", target=wire.MEDIA_PATH, authorization=authorization,
                                   body=body, expires=self.approval.expires)
            payload = _media(reply, submit=True)
            self._settle("acknowledged", payload["id"])
        except (ValueError, OSError, http.client.HTTPException, RecursionError, sqlite3.Error):
            try:
                self._settle("unknown")
            except (ValueError, sqlite3.Error):
                pass  # The already-durable dispatching row still forbids a second POST.
            raise _Reject(502, "RELAY_UPSTREAM_UNKNOWN") from None
        # Never expose a result capability or raw supplier metadata in a POST ack.
        return wire.Wire(201,"application/json", _encode({k:payload[k] for k in ("object","id","model","status")}))

    def _allowed_id(self, authorization, supplier_id):
        self._auth(authorization)
        with closing(self._db()) as conn:
            row = conn.execute("""SELECT 1 FROM attempt WHERE job=? AND approval_sha=? AND
                     supplier_id=? AND state='acknowledged'""",
                     (self.approval.job_id,self.approval.fingerprint,supplier_id)).fetchone()
        if not row:
            raise _Reject(404, "RELAY_UNKNOWN_SUPPLIER_ID")

    def status(self, authorization, supplier_id, *, artifact=False):
        self._allowed_id(authorization,supplier_id)
        answer = self._upstream(method="GET", target=wire.MEDIA_PATH + "/" + supplier_id, authorization=authorization)
        raw = _media(answer, supplier_id=supplier_id)
        result = {k:raw[k] for k in ("object","id","model","status")}
        usage = raw.get("usage")
        if isinstance(usage,dict):
            result["usage"] = {k:usage[k] for k in ("cost_rub","cost","output_units") if k in usage}
        if raw["status"] == "completed":
            target = image_target(answer.body, supplier_id)
            if artifact:
                policy.allow_artifact(raw, known_id=supplier_id, approved_rub=self.approval.cap)
                if usage.get("cost") is not None:
                    if type(usage["cost"]) not in (str,int,Decimal):
                        raise ValueError("invalid native cost alias")
                    try:
                        if Decimal(usage["cost"]) != Decimal(usage["cost_rub"]):
                            raise ValueError("conflicting native cost")
                    except ArithmeticError:
                        raise ValueError("invalid native cost alias") from None
                asset = self._upstream(method="ASSET",target=target)  # Deliberately no bearer.
                if (asset.status != 200 or asset.mime not in wire.IMAGE_TYPES
                        or not 0 < len(asset.body) <= wire.ASSET_LIMIT or not _is_image(asset)):
                    raise ValueError("invalid image")
                return asset
            result["data"] = [{"url":"https://" + wire.ASSET_HOST + target.split("?",1)[0]}]
        elif artifact:
            raise ValueError("unverified native receipt")
        return wire.Wire(200,"application/json",_encode(result))


def _media(reply, *, supplier_id=None, submit=False):
    if (reply.status not in ({200,201} if submit else {200})
            or reply.mime != "application/json" or not 0 < len(reply.body) <= wire.JSON_LIMIT):
        raise ValueError("invalid upstream response")
    raw = json.loads(reply.body, parse_float=Decimal, object_pairs_hook=policy._pairs, parse_constant=policy._reject)
    if (type(raw) is not dict or raw.get("object") != "media.generation" or raw.get("model") != policy.MODEL
            or type(raw.get("id")) is not str or not policy.ID.fullmatch(raw["id"])
            or supplier_id is not None and raw["id"] != supplier_id
            or type(raw.get("status")) is not str or raw["status"] not in _STATES):
        raise ValueError("invalid upstream identity")
    return raw


def _encode(body):
    return json.dumps(body, default=str, separators=(",",":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def _is_image(asset):
    b = asset.body
    return ((asset.mime == "image/png" and b.startswith(b"\x89PNG\r\n\x1a\n")) or
            (asset.mime == "image/jpeg" and b.startswith(b"\xff\xd8\xff")) or
            (asset.mime == "image/webp" and b[:4] == b"RIFF" and b[8:12] == b"WEBP"))


class Handler(BaseHandler):
    """Reuses response/no-log framing only, not the generic Seedream dispatch."""

    def _read(self, size):
        deadline = time.monotonic() + 3
        body = bytearray()
        while len(body) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("body deadline")
            self.connection.settimeout(remaining)
            chunk = self.rfile.read1(size-len(body))
            if not chunk:
                raise ValueError("truncated body")
            body.extend(chunk)
        return bytes(body)

    def dispatch(self):
        lengths = self.headers.get_all("Content-Length") or []
        if (self.request_version not in {"HTTP/1.0","HTTP/1.1"}
                or self.headers.get_all("Host") != [policy.HOST]
                or any(self.headers.get_all(h) for h in ("Transfer-Encoding","Authorization-Info","Cookie",
                                                        "Content-Encoding","Proxy-Authorization","Expect"))):
            return self.reply(400,error("RELAY_FRAMING_INVALID"))
        relay = self.server.nano25
        try:
            if self.command == "GET" and self.path in {"/readyz","/healthz"} and lengths in ([], ["0"]):
                return self.reply(204,b"") if self.path == "/healthz" or relay.ready() else self.reply(503,b"")
            auth = self.headers.get_all("Authorization") or []
            if len(auth) != 1:
                raise _Reject(401,"RELAY_UNAUTHORIZED")
            relay._auth(auth[0])
            if self.command == "POST" and self.path == wire.MEDIA_PATH:
                if (len(lengths) != 1 or not _SIZE.fullmatch(lengths[0]) or int(lengths[0]) > _MAX_POST
                        or self.headers.get_all("Content-Type") != ["application/json"]):
                    raise _Reject(400,"RELAY_FRAMING_INVALID")
                response = relay.submit(auth[0],self._read(int(lengths[0])))
            elif self.command == "GET" and lengths in ([],["0"]):
                prefix = _ARTIFACT if self.path.startswith(_ARTIFACT) else wire.MEDIA_PATH + "/"
                candidate = self.path.removeprefix(prefix) if self.path.startswith(prefix) else ""
                if not policy.ID.fullmatch(candidate):
                    raise _Reject(403,"RELAY_PATH_FORBIDDEN")
                response = relay.status(auth[0],candidate,artifact=prefix == _ARTIFACT)
            else:
                raise _Reject(403,"RELAY_PATH_FORBIDDEN")
        except _Reject as exc:
            return self.reply(exc.status,error(exc.public_code))
        except (ValueError, OSError, http.client.HTTPException, RecursionError, sqlite3.Error):
            code = "RELAY_BODY_INVALID" if self.command == "POST" else "RELAY_INVALID_UPSTREAM"
            return self.reply(400 if self.command == "POST" else 502,error(code))
        return self.reply(response.status,response.body,response.mime)

    do_GET = dispatch
    do_POST = dispatch


def _approval():
    env = os.environ
    if env.get("IZO_POLZA_NANO25_RELAY_ENABLED") != "1":
        raise SystemExit("NANO25_RELAY_DISABLED")
    cap = env.get("IZO_POLZA_NANO25_APPROVED_RUB","")
    if not _AMOUNT.fullmatch(cap):
        raise ValueError("invalid cap")
    return Approval(env["IZO_POLZA_NANO25_JOB_ID"], Decimal(cap),
                    env["IZO_POLZA_NANO25_PROMPT_SHA256"], env["IZO_POLZA_NANO25_BEARER_SHA256"],
                    datetime.fromisoformat(env["IZO_POLZA_NANO25_EXPIRES_UTC"]))


def _owned_directory(path, mode):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or (info.st_uid, info.st_gid) != (UID,GID)
            or stat.S_IMODE(info.st_mode) != mode):
        raise ValueError("invalid relay directory")


def main():
    """Requires two explicitly mounted owned directories and a one-activation config."""
    import fcntl

    approval = _approval()
    _owned_directory(SOCKET.parent, 0o750)
    _owned_directory(STATE_DIR, 0o700)
    os.umask(0o077)
    lock_path = STATE_DIR / "relay.lock"
    with os.fdopen(os.open(lock_path,os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,0o600), "rb") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        db_path = STATE_DIR / "attempt.sqlite3"
        if os.path.lexists(db_path):
            existing = db_path.lstat()
            if (not stat.S_ISREG(existing.st_mode) or existing.st_uid != UID
                    or existing.st_nlink != 1 or stat.S_IMODE(existing.st_mode) != 0o600):
                raise ValueError("invalid relay db")
        if os.path.lexists(SOCKET):
            existing = SOCKET.lstat()
            if not stat.S_ISSOCK(existing.st_mode) or existing.st_uid != UID:
                raise ValueError("invalid existing socket")
            SOCKET.unlink()
        with UnixServer(str(SOCKET),Handler) as server:
            server.nano25 = AttemptRelay(approval,db_path)
            SOCKET.chmod(0o660)
            server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, sqlite3.Error):
        raise SystemExit("NANO25_RELAY_CONFIGURATION_INVALID") from None
