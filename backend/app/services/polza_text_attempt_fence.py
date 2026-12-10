"""Record the one allowed Polza send on an existing IZO token reservation."""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from ..integrations.polza import polza_public_model_id

MARKER_KEY = "polzaDispatchV1"
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_MAX_META = 65_536


def _unique(pairs):
    keys = dict(pairs)
    if len(keys) != len(pairs):
        raise ValueError("Nonunique reservation metadata")
    return keys


def _invalid_constant(_):
    raise ValueError("Nonfinite reservation metadata")


def _metadata(raw):
    if not isinstance(raw, str) or len(raw) > _MAX_META:
        return None
    try:
        value = json.loads(raw, object_pairs_hook=_unique, parse_float=Decimal, parse_constant=_invalid_constant)
    except (ValueError, RecursionError, InvalidOperation):
        return None
    return value if isinstance(value, dict) else None


def claim_polza_text_attempt(connect: Callable[[], sqlite3.Connection], *, user_id: str, request_id: str,
                             fingerprint: str, public_model_id: str, now: datetime | None = None) -> bool:
    """Commit a first-attempt marker; False or any exception never authorizes I/O."""
    if not all(type(v) is str and 0 < len(v) <= 256 for v in (user_id, request_id, public_model_id, fingerprint)):
        return False
    try:
        if not _FINGERPRINT.fullmatch(fingerprint) or polza_public_model_id(public_model_id) != public_model_id:
            return False
    except ValueError:
        return False
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT p.charge_json,p.lease_expires_at,p.charged_ledger_id,l.meta_json "
            "FROM phone_chat_requests p JOIN token_ledger l ON l.user_id=p.user_id AND l.id=p.charged_ledger_id "
            "WHERE p.user_id=? AND p.request_id=? AND p.request_fingerprint=? AND p.model=? "
            "AND p.state='processing' AND p.provider='polza' AND l.reason='chat' AND l.delta<=0",
            (user_id, request_id, fingerprint, public_model_id),
        ).fetchone()
        if row is None:
            return False
        raw, expiration, ledger_id, ledger_raw = row
        charge, meta = _metadata(raw), _metadata(ledger_raw)
        if charge is None or meta is None or not ledger_id or MARKER_KEY in charge or charge.get("ledger_id") != ledger_id:
            return False
        identity = {"mode": "phone_chat", "request_id": request_id, "provider": "polza", "model": public_model_id}
        if any(meta.get(k) != v for k, v in identity.items()):
            return False
        cost = meta.get("cost_millitokens")
        if type(cost) is not int or cost <= 0 or type(charge.get("cost_millitokens")) is not int or charge["cost_millitokens"] != cost:
            return False
        try:
            lease = datetime.fromisoformat(expiration)
        except (ValueError, TypeError):
            return False
        current = now if now is not None else datetime.now(timezone.utc)
        if not isinstance(current, datetime) or current.utcoffset() is None or lease.utcoffset() is None or lease <= current:
            return False
        end = len(raw.rstrip()) - 1
        marker = json.dumps(current.astimezone(timezone.utc).isoformat())
        updated = raw[:end] + ',"polzaDispatchV1":' + marker + raw[end:]
        if len(updated) > _MAX_META:
            return False
        changed = conn.execute(
            "UPDATE phone_chat_requests SET charge_json=? WHERE user_id=? AND request_id=? AND state='processing'",
            (updated, user_id, request_id),
        ).rowcount
        if changed != 1:
            conn.rollback()
            return False
        conn.commit()
        return True

