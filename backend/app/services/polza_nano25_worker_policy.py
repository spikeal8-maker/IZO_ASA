"""Closed live-worker authority: one pre-admitted Nano job, no public grant issuance."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import hmac
import json
import os
import re

from ..integrations.polza_media import validate_image_prompt
from . import polza_image_dispatch as fence
from .polza_image_quote import NANO_BANANA_ID, supplier_image_quote

GRANT = "polzaNano25OwnerV1"
_OWNER = "IZO_POLZA_NANO25_INTERNAL_OWNER"
_ON = "IZO_POLZA_NANO25_OWNER_ENABLED"
_JOB = "IZO_POLZA_NANO25_JOB_ID"
_APPROVAL = "IZO_POLZA_NANO25_APPROVED_RUB"
_AMOUNT = re.compile(r"(?:0|[1-9][0-9]?)(?:\.[0-9]{1,2})?\Z")
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_LIFE = timedelta(minutes=5)
_DENIED = "POLZA_NANO25_OWNER_GRANT_REQUIRED"


def _utc(value):
    value = datetime.fromisoformat(value)
    if value.utcoffset() != timedelta(0):
        raise ValueError(_DENIED)
    return value


def _digest(value):
    return sha256(value.encode("utf-8", "strict")).hexdigest()


def _session_digest(value):
    return _digest("izo:polza-nano25-worker:v1:" + value)


def _principal(conn, user_id, job_id):
    owner = os.getenv(_OWNER)
    if os.getenv(_ON) != "1" or not owner or not _ID.fullmatch(owner) or not job_id or job_id != os.getenv(_JOB):
        raise PermissionError(_DENIED)
    row = conn.execute("SELECT internal_user_id,role,banned FROM users WHERE id=?", (user_id,)).fetchone()
    if row is None or row[0] != owner or row[1] != "admin" or row[2] not in (None, 0):
        raise PermissionError(_DENIED)
    return owner


def _active_session(conn, owner, user_id, session_digest, now):
    rows = conn.execute(
        """SELECT id,expires_at FROM auth_sessions WHERE internal_user_id=? AND legacy_user_id=?
           AND revoked_at IS NULL AND expires_at>? ORDER BY expires_at DESC LIMIT 33""",
        (owner, user_id, now.isoformat()),
    ).fetchall()
    if len(rows) > 32:
        raise PermissionError(_DENIED)
    for row in rows:
        if _utc(row[1]) > now and hmac.compare_digest(_session_digest(row[0]), session_digest):
            return
    raise PermissionError(_DENIED)


def _quote_matches(conn, meta, now):
    bill = meta["billing"]
    if bill["model_id"] != NANO_BANANA_ID:
        raise PermissionError(_DENIED)
    cap, revision, observed_at = supplier_image_quote(conn, now=now, model_id=NANO_BANANA_ID)
    approved = os.getenv(_APPROVAL, "")
    if (not _AMOUNT.fullmatch(approved) or not 0 < cap <= 10 or Decimal(approved) != cap
            or Decimal(bill["quote_rub"]) != cap or bill.get("catalog_revision") != revision
            or bill.get("observed_at") != observed_at):
        raise PermissionError(_DENIED)
    return cap


def bind_owner_admission(conn, *, trusted_admin, job_id, user_id, prompt, now=None, expires_at=None):
    """Call only after require_trusted_admin and inside the new job's admission transaction."""
    if not conn.in_transaction:
        raise PermissionError(_DENIED)
    now = now or datetime.now(timezone.utc)
    expires = expires_at if expires_at is not None else now + _LIFE
    if (now.utcoffset() != timedelta(0) or type(expires) is not datetime or expires.utcoffset() != timedelta(0)
            or not now < expires <= now + _LIFE):
        raise PermissionError(_DENIED)
    owner = _principal(conn, user_id, job_id)
    session_id = trusted_admin.get("session_id")
    if (trusted_admin.get("internal_user_id") != owner or trusted_admin.get("legacy_user_id") != user_id
            or not isinstance(session_id, str) or not _ID.fullmatch(session_id)):
        raise PermissionError(_DENIED)
    session_digest = _session_digest(session_id)
    _active_session(conn, owner, user_id, session_digest, now)
    ledger_id = fence.ledger_for_job(conn, job_id=job_id, user_id=user_id)
    status, fingerprint, meta = fence._row(conn, job_id, user_id, ledger_id)
    validate_image_prompt(prompt)
    _quote_matches(conn, meta, now)
    if status != "queued" or GRANT in meta or fence.MARKER in meta or not _HEX.fullmatch(fingerprint):
        raise PermissionError(_DENIED)
    grant = {"owner": owner, "session": session_digest, "job": job_id,
             "fingerprint": fingerprint, "prompt": _digest(prompt.strip()),
             "expires": expires.isoformat()}
    encoded = json.dumps(meta | {GRANT: grant}, ensure_ascii=False, allow_nan=False)
    if len(encoded) > fence._LIMIT:
        raise PermissionError(_DENIED)
    conn.execute("UPDATE token_ledger SET meta_json=? WHERE id=?", (encoded, ledger_id))


def authorized_cap(conn, *, job_id, user_id, prompt, before_submit=False, now=None):
    """Pending or unknown work cannot dispatch without a current one-use owner/job binding."""
    now = now or datetime.now(timezone.utc)
    owner = _principal(conn, user_id, job_id)
    ledger_id = fence.ledger_for_job(conn, job_id=job_id, user_id=user_id)
    _, fingerprint, meta = fence._row(conn, job_id, user_id, ledger_id)
    validate_image_prompt(prompt)
    grant = meta.get(GRANT)
    if (type(grant) is not dict or set(grant) != {"owner", "session", "job", "fingerprint", "prompt", "expires"}
            or (grant["owner"], grant["job"], grant["fingerprint"], grant["prompt"])
            != (owner, job_id, fingerprint, _digest(prompt.strip()))
            or not isinstance(grant["session"], str) or not _HEX.fullmatch(grant["session"])):
        raise PermissionError(_DENIED)
    bill = meta["billing"]
    if bill["model_id"] != NANO_BANANA_ID:
        raise PermissionError(_DENIED)
    marker = meta.get(fence.MARKER)
    if before_submit or marker is None:
        if not now < _utc(grant["expires"]) <= now + _LIFE:
            raise PermissionError(_DENIED)
        _active_session(conn, owner, user_id, grant["session"], now)
        return _quote_matches(conn, meta, now)
    # Already sent: reconcile by known ID even after session/price expires; never re-submit.
    return Decimal(bill["quote_rub"])


class GuardedNano25Transport:
    def __init__(self, inner, connect, job_id, user_id, quote):
        self._inner, self._connect, self._job, self._user, self._quote = inner, connect, job_id, user_id, quote

    async def submit(self, prompt):
        try:
            with closing(self._connect()) as conn:
                cap = authorized_cap(conn, job_id=self._job, user_id=self._user, prompt=prompt, before_submit=True)
        except (PermissionError, ValueError, KeyError, ArithmeticError) as exc:
            raise ValueError(_DENIED) from exc
        if cap != self._quote:
            raise ValueError(_DENIED)
        return await self._inner.submit(prompt)

    async def status(self, supplier_id):
        return await self._inner.status(supplier_id)

    async def download(self, supplier_id):
        return await self._inner.download(supplier_id)
