"""Persist one Polza text-video submit permit; no supplier I/O or settlement.

Caller must first use generation_admission with a server-verified quote and a
paid balance reservation in its SQLite transaction. This service is not routed.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import dataclass
from decimal import Decimal
import json
import re
import sqlite3
from uuid import uuid4

MARKER = "polzaVideoDispatchV1"
_FINGERPRINT = re.compile(r"[a-f0-9]{64}\Z")
_MODEL = re.compile(r"polza:[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}\Z")
_GRANT = re.compile(r"[a-f0-9]{32}\Z")
_OPAQUE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_MAX_LEDGER_JSON = 65536


@dataclass(frozen=True)
class OwnedVideo:
    """Trusted values from persisted admission and the verified server quote."""

    job_id: str
    user_id: str
    request_fingerprint: str
    model_id: str
    clip_quote_rub: Decimal
    credits: int

    def billing_quote(self) -> str:
        value = self.clip_quote_rub
        if (
            any(type(x) is not str or not 1 <= len(x) <= 200 for x in (self.job_id, self.user_id))
            or self.user_id == "demo_user"
            or type(self.request_fingerprint) is not str or not _FINGERPRINT.fullmatch(self.request_fingerprint)
            or type(self.model_id) is not str or not _MODEL.fullmatch(self.model_id)
            or type(self.credits) is not int or not 1 <= self.credits <= 10000
            or type(value) is not Decimal or not value.is_finite()
            or not 0 < value <= 1_000_000 or value.as_tuple().exponent < -8
        ):
            raise ValueError("POLZA_VIDEO_INVALID_ADMISSION")
        return format(value.normalize(), "f")


@dataclass(frozen=True)
class Permit:
    action: str  # send, hold or poll
    grant: str | None = None
    supplier_id: str | None = None


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate ledger key")
    return result


@contextmanager
def _write(connect):
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        yield conn


def _owned(conn: sqlite3.Connection, video: OwnedVideo):
    cost = video.billing_quote()
    rows = conn.execute(
        """SELECT j.status,a.request_fingerprint,l.id,l.delta,l.meta_json
           FROM jobs j JOIN generation_admissions a ON a.job_id=j.id AND a.user_id=j.user_id
           JOIN token_ledger l ON l.user_id=j.user_id
           WHERE j.id=? AND j.user_id=? AND j.provider='polza' AND j.mode='text_to_video'
             AND l.reason='generation' AND l.delta<0
             AND CASE WHEN json_valid(l.meta_json) THEN json_extract(l.meta_json,'$.jobId')=? ELSE 0 END
             AND NOT EXISTS(SELECT 1 FROM generation_refunds f WHERE f.job_id=j.id)
           LIMIT 2""",
        (video.job_id, video.user_id, video.job_id),
    ).fetchall()
    if len(rows) != 1:
        raise ValueError("POLZA_VIDEO_RESERVATION_MISMATCH")
    status, fingerprint, ledger, debit, raw = rows[0]
    if fingerprint != video.request_fingerprint or debit != -video.credits or type(raw) is not str or len(raw) > _MAX_LEDGER_JSON:
        raise ValueError("POLZA_VIDEO_RESERVATION_MISMATCH")
    try:
        meta = json.loads(raw, object_pairs_hook=_unique_pairs)
    except (ValueError, RecursionError):
        raise ValueError("POLZA_VIDEO_RESERVATION_MISMATCH") from None
    billing = meta.get("billing") if isinstance(meta, dict) else None
    expected = {"provider": "polza", "model_id": video.model_id, "currency": "RUB", "unit": "video", "quote_rub": cost}
    if (
        not isinstance(billing, dict) or any(billing.get(key) != v for key, v in expected.items())
        or meta.get("provider") != "polza" or meta.get("jobId") != video.job_id
        or type(meta.get("daily_part")) is not int or meta["daily_part"] != 0
        or type(meta.get("balance_part")) is not int or meta["balance_part"] != video.credits
    ):
        raise ValueError("POLZA_VIDEO_RESERVATION_MISMATCH")
    return status, ledger, meta


def _save(conn, ledger, meta, marker):
    body = json.dumps({**meta, MARKER: marker}, ensure_ascii=False, allow_nan=False)
    if len(body) > _MAX_LEDGER_JSON:
        raise ValueError("POLZA_VIDEO_LEDGER_TOO_LARGE")
    conn.execute("UPDATE token_ledger SET meta_json=? WHERE id=?", (body, ledger))


def _read_marker(meta: dict, video: OwnedVideo) -> dict | None:
    if MARKER not in meta:
        return None
    mark = meta[MARKER]
    if not isinstance(mark, dict) or mark.get("request_fingerprint") != video.request_fingerprint:
        raise ValueError("POLZA_VIDEO_INVALID_MARKER")
    if set(mark) == {"request_fingerprint", "grant"} and type(mark["grant"]) is str and _GRANT.fullmatch(mark["grant"]):
        return mark
    if set(mark) == {"request_fingerprint", "supplier_id"} and type(mark["supplier_id"]) is str and _OPAQUE_ID.fullmatch(mark["supplier_id"]):
        return mark
    raise ValueError("POLZA_VIDEO_INVALID_MARKER")


def claim_submit(connect: Callable[[], sqlite3.Connection], video: OwnedVideo) -> Permit:
    """Commit first-send intent before the caller dispatches. A crash stays held."""
    from . import polza_video_qa as qa

    with _write(connect) as conn:
        status, ledger, meta = _owned(conn, video)
        mark = _read_marker(meta, video)
        active, scope = qa.current()
        if active and not qa.can_work(conn,scope,video.job_id):
            raise ValueError("POLZA_VIDEO_QA_JOB_NOT_AUTHORIZED")
        if mark is not None:
            if "supplier_id" in mark:
                return Permit("poll", supplier_id=mark["supplier_id"])
            return Permit("hold")
        if status != "queued":
            raise ValueError("POLZA_VIDEO_JOB_NOT_DISPATCHABLE")
        grant = uuid4().hex
        _save(conn, ledger, meta, {"request_fingerprint": video.request_fingerprint, "grant": grant})
        return Permit("send", grant=grant)


def remember_supplier_id(
    connect: Callable[[], sqlite3.Connection], video: OwnedVideo, *, grant: str, supplier_id: str,
) -> bool:
    """Persist the verified ID from the one granted response. It can only be polled."""
    if type(grant) is not str or not _GRANT.fullmatch(grant):
        raise ValueError("POLZA_VIDEO_INVALID_GRANT")
    if type(supplier_id) is not str or not _OPAQUE_ID.fullmatch(supplier_id):
        raise ValueError("POLZA_VIDEO_INVALID_SUPPLIER_ID")
    with _write(connect) as conn:
        _, ledger, meta = _owned(conn, video)
        mark = _read_marker(meta, video)
        if mark is None or mark.get("grant") != grant:
            return False
        _save(conn, ledger, meta, {"request_fingerprint": video.request_fingerprint, "supplier_id": supplier_id})
        return True
