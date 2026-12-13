"""One Polza supplier submit anchored in the existing IZO token ledger.

The application owns the enclosing admission and settlement; these helpers
only commit attempt metadata. An ambiguous dispatch always stays on hold.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import dataclass
from decimal import Decimal
import json
import re
import sqlite3
import uuid

from .polza_image_quote import MODEL_ID, NANO_BANANA_ID

MARKER = "polzaImageDispatchV1"
_ID = re.compile(r"(?:aig_[A-Za-z0-9_-]{1,96}|gen_[0-9]{8,32})\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_ID_TOKEN = re.compile(r"[0-9a-f]{32}\Z")
_LIMIT = 65536


@dataclass(frozen=True)
class Dispatch:
    action: str  # send, hold, poll, completed, failed
    token: str | None = None
    supplier_id: str | None = None
    actual_rub: Decimal | None = None


def _rub(value: Decimal, *, zero: bool) -> str:
    if type(value) is not Decimal or not value.is_finite() or not (0 <= value <= 1_000_000):
        raise ValueError("POLZA_IMAGE_RUB_INVALID")
    if (not zero and not value) or value.as_tuple().exponent < -8:
        raise ValueError("POLZA_IMAGE_RUB_INVALID")
    return format(value.normalize(), "f") if value else "0"


def _pairs(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate key")
    return result


@contextmanager
def _write(connect):
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        yield conn


def _row(conn, job_id, user_id, ledger_id):
    row = conn.execute(
        """SELECT j.status,a.request_fingerprint,l.delta,l.meta_json
           FROM jobs j JOIN generation_admissions a ON a.job_id=j.id AND a.user_id=j.user_id
           JOIN token_ledger l ON l.user_id=j.user_id
           WHERE j.id=? AND j.user_id=? AND j.provider='polza' AND j.mode='text_to_image'
             AND l.id=? AND l.reason='generation' AND l.delta<0
             AND NOT EXISTS(SELECT 1 FROM generation_refunds f WHERE f.job_id=j.id)""",
        (job_id, user_id, ledger_id),
    ).fetchone()
    if row is None or type(row[3]) is not str or len(row[3]) > _LIMIT:
        raise ValueError("POLZA_IMAGE_RESERVATION_MISMATCH")
    try:
        meta = json.loads(row[3], object_pairs_hook=_pairs)
    except (ValueError, RecursionError):
        raise ValueError("POLZA_IMAGE_RESERVATION_MISMATCH") from None
    billing = meta.get("billing") if isinstance(meta, dict) else None
    expected = {"provider": "polza", "currency": "RUB", "unit": "image"}
    if (not isinstance(billing, dict) or any(billing.get(key) != value for key, value in expected.items())
            or billing.get("model_id") not in (MODEL_ID, NANO_BANANA_ID)
            or meta.get("jobId") != job_id or meta.get("provider") != "polza"
            or type(meta.get("daily_part")) is not int or meta["daily_part"] != 0
            or type(meta.get("balance_part")) is not int or meta["balance_part"] != -row[2]):
        raise ValueError("POLZA_IMAGE_RESERVATION_MISMATCH")
    return row[0], row[1], meta


def ledger_for_job(conn: sqlite3.Connection, *, job_id: str, user_id: str) -> str:
    rows = conn.execute(
        """SELECT id FROM token_ledger WHERE user_id=? AND reason='generation' AND delta<0
           AND CASE WHEN json_valid(meta_json)
               THEN json_extract(meta_json,'$.jobId')=? AND json_extract(meta_json,'$.provider')='polza'
               ELSE 0 END LIMIT 2""", (user_id, job_id),
    ).fetchall()
    if len(rows) != 1:
        raise ValueError("POLZA_IMAGE_RESERVATION_MISMATCH")
    return rows[0][0]


def _save(conn, ledger_id, meta, marker):
    payload = json.dumps({**meta, MARKER: marker}, ensure_ascii=False, allow_nan=False)
    if len(payload) > _LIMIT:
        raise ValueError("POLZA_IMAGE_RESERVATION_TOO_LARGE")
    conn.execute("UPDATE token_ledger SET meta_json=? WHERE id=?", (payload, ledger_id))


def _decision(marker):
    state = marker.get("state")
    actual = marker.get("actual_rub")
    if state not in {"dispatching", "unknown", "submitted", "completed", "failed"}:
        raise ValueError("POLZA_IMAGE_ATTEMPT_CORRUPT")
    if state in {"submitted", "completed", "failed"} and not _ID.fullmatch(str(marker.get("supplier_id") or "")):
        raise ValueError("POLZA_IMAGE_ATTEMPT_CORRUPT")
    return Dispatch(
        {"dispatching": "hold", "unknown": "hold", "submitted": "poll"}.get(state, state),
        supplier_id=marker.get("supplier_id"), actual_rub=None if actual is None else Decimal(actual),
    )


def claim(
    connect: Callable[[], sqlite3.Connection], *, job_id: str, user_id: str, fingerprint: str, ledger_id: str,
    model_id: str, quote_rub: Decimal,
) -> Dispatch:
    """Commit persisted first-submit intent before HTTP, never grant it again."""
    quote = _rub(quote_rub, zero=False)
    if (type(fingerprint) is not str or not _HASH.fullmatch(fingerprint) or model_id not in (MODEL_ID, NANO_BANANA_ID)
            or user_id == "demo_user" or any(type(x) is not str or not 1 <= len(x) <= 200 for x in (job_id,user_id,ledger_id))):
        raise ValueError("POLZA_IMAGE_DISPATCH_IDENTITY")
    with _write(connect) as conn:
        status, stored_fingerprint, meta = _row(conn, job_id, user_id, ledger_id)
        if (stored_fingerprint != fingerprint or meta["billing"].get("model_id") != model_id
                or meta["billing"].get("quote_rub") != quote):
            raise ValueError("POLZA_IMAGE_RESERVATION_MISMATCH")
        if MARKER in meta:
            marker = meta[MARKER]
            if not isinstance(marker, dict) or marker.get("fingerprint") != fingerprint:
                raise ValueError("POLZA_IMAGE_ATTEMPT_CORRUPT")
            return _decision(marker)
        if status not in {"queued", "uploading"}:
            raise ValueError("POLZA_IMAGE_JOB_NOT_DISPATCHABLE")
        token = uuid.uuid4().hex
        _save(conn, ledger_id, meta, {"fingerprint": fingerprint, "token": token, "state": "dispatching"})
        return Dispatch("send", token=token)


def _transition(connect, *, job_id, user_id, ledger_id, token, update) -> bool:
    if type(token) is not str or not _ID_TOKEN.fullmatch(token):
        return False
    with _write(connect) as conn:
        _, fingerprint, meta = _row(conn, job_id, user_id, ledger_id)
        marker = meta.get(MARKER)
        if (not isinstance(marker, dict) or marker.get("fingerprint") != fingerprint
                or marker.get("token") != token or marker.get("state") != "dispatching"):
            return False
        _save(conn, ledger_id, meta, {**marker, **update})
        return True


def mark_unknown(connect, *, job_id, user_id, ledger_id, token, evidence: dict[str, str | int] | None = None) -> bool:
    update: dict[str, object] = {"state": "unknown"}
    if evidence:
        update["submitEvidence"] = evidence
    return _transition(connect, job_id=job_id, user_id=user_id, ledger_id=ledger_id, token=token, update=update)


def remember_supplier_id(connect, *, job_id, user_id, ledger_id, token, supplier_id) -> bool:
    if type(supplier_id) is not str or not _ID.fullmatch(supplier_id):
        raise ValueError("POLZA_IMAGE_SUPPLIER_ID_INVALID")
    return _transition(connect, job_id=job_id, user_id=user_id, ledger_id=ledger_id, token=token,
                       update={"state": "submitted", "supplier_id": supplier_id})


def record_terminal(connect, *, job_id, user_id, ledger_id, supplier_id, state, actual_rub: Decimal | None) -> bool:
    """Store the supplier receipt, not a financial or gallery side effect."""
    if type(supplier_id) is not str or not _ID.fullmatch(supplier_id) or state not in {"completed", "failed"}:
        raise ValueError("POLZA_IMAGE_RECEIPT_INVALID")
    actual = None if actual_rub is None else _rub(actual_rub, zero=True)
    with _write(connect) as conn:
        _, fingerprint, meta = _row(conn, job_id, user_id, ledger_id)
        marker = meta.get(MARKER)
        if not isinstance(marker, dict) or marker.get("fingerprint") != fingerprint or marker.get("supplier_id") != supplier_id:
            return False
        if marker.get("state") in {"completed", "failed"}:
            if (marker["state"], marker.get("actual_rub")) != (state, actual):
                raise ValueError("POLZA_IMAGE_RECEIPT_CONFLICT")
            return False
        if marker.get("state") != "submitted":
            return False
        _save(conn, ledger_id, meta, {**marker, "state": state, "actual_rub": actual})
        return True
