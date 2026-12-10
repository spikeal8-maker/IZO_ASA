"""Persist one private supplier receipt against a proven Polza attempt."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta
from typing import Any

from ..integrations.polza import polza_public_model_id
from .polza_text_attempt_fence import MARKER_KEY, _FINGERPRINT, _MAX_META, _metadata
from .polza_text_receipt import build_polza_text_receipt

RECEIPT_FIELD = "polzaReceiptV1"


def _committed_marker(value: object) -> bool:
    if type(value) is not str or len(value) > 40:
        return False
    try:
        return datetime.fromisoformat(value).utcoffset() == timedelta(0)
    except ValueError:
        return False


def record_polza_text_attempt_receipt(
    connect: Callable[[], sqlite3.Connection], *, user_id: str, request_id: str,
    fingerprint: str, public_model_id: str, provider_payload: Any,
) -> bool:
    """Store the first receipt or acknowledge an identical repeat, not a conflicting one."""
    if not all(type(v) is str and 0 < len(v) <= 256 for v in (user_id, request_id, public_model_id, fingerprint)):
        return False
    try:
        if not _FINGERPRINT.fullmatch(fingerprint) or polza_public_model_id(public_model_id) != public_model_id:
            return False
    except ValueError:
        return False
    receipt = build_polza_text_receipt(provider_payload)
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT p.charge_json,p.charged_ledger_id,l.meta_json "
            "FROM phone_chat_requests p JOIN token_ledger l ON l.user_id=p.user_id AND l.id=p.charged_ledger_id "
            "WHERE p.user_id=? AND p.request_id=? AND p.request_fingerprint=? AND p.model=? "
            "AND p.provider='polza' AND l.reason='chat' AND l.delta<=0",
            (user_id, request_id, fingerprint, public_model_id),
        ).fetchone()
        if row is None:
            return False
        raw, ledger_id, ledger_raw = row
        charge, meta = _metadata(raw), _metadata(ledger_raw)
        if charge is None or meta is None or not ledger_id or charge.get("ledger_id") != ledger_id:
            return False
        if not _committed_marker(charge.get(MARKER_KEY)):
            return False
        identity = {"mode": "phone_chat", "request_id": request_id, "provider": "polza", "model": public_model_id}
        if any(meta.get(k) != v for k, v in identity.items()):
            return False
        cost = meta.get("cost_millitokens")
        if type(cost) is not int or cost <= 0 or type(charge.get("cost_millitokens")) is not int or charge["cost_millitokens"] != cost:
            return False
        if RECEIPT_FIELD in charge:
            try:
                return (json.dumps(charge[RECEIPT_FIELD], sort_keys=True, allow_nan=False)
                        == json.dumps(receipt, sort_keys=True, allow_nan=False))
            except (TypeError, ValueError):
                return False
        end = len(raw.rstrip()) - 1
        updated = raw[:end] + ',"polzaReceiptV1":' + json.dumps(receipt, ensure_ascii=True, separators=(",", ":")) + raw[end:]
        if len(updated) > _MAX_META:
            return False
        changed = conn.execute(
            "UPDATE phone_chat_requests SET charge_json=? WHERE user_id=? AND request_id=? AND charge_json=?",
            (updated, user_id, request_id, raw),
        ).rowcount
        if changed != 1:
            conn.rollback()
            return False
        conn.commit()
        return True

