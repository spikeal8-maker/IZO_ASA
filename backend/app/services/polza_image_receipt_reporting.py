"""Read verified native-RUB image usage; never mutate billing or infer a charge."""
from collections import Counter
from decimal import Decimal
import json
import re
import sqlite3

from .polza_image_dispatch import MARKER
from .polza_image_quote import MODEL_ID, NANO_BANANA_ID


_SUPPLIER_ID = re.compile(r"(?:aig_[A-Za-z0-9_-]{1,96}|gen_[0-9]{8,32})")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_ATTEMPT = re.compile(r"[0-9a-f]{32}")
_RUB = re.compile(r"(?:0|[1-9][0-9]{0,6})(?:\.[0-9]{0,7}[1-9])?")


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("ambiguous receipt metadata")
    return result


def _amount(raw):
    if not isinstance(raw, str) or not _RUB.fullmatch(raw):
        return None
    value = Decimal(raw)
    return value if value <= 1_000_000 else None


def _read_receipt(raw, *, job_id, fingerprint, delta):
    try:
        meta = json.loads(raw, object_pairs_hook=_unique_pairs)
    except (ValueError, RecursionError):
        return None
    if not isinstance(meta, dict) or meta.get("jobId") != job_id or meta.get("provider") != "polza":
        return None
    if type(meta.get("balance_part")) is not int or meta["balance_part"] != -delta:
        return None
    if type(meta.get("daily_part")) is not int or meta["daily_part"] != 0:
        return None
    billing, receipt = meta.get("billing"), meta.get(MARKER)
    if not isinstance(billing, dict) or not isinstance(receipt, dict):
        return None
    if (billing.get("provider"), billing.get("currency"), billing.get("unit")) != ("polza", "RUB", "image"):
        return None
    if billing.get("model_id") not in (MODEL_ID, NANO_BANANA_ID):
        return None
    token, supplier_id = receipt.get("token"), receipt.get("supplier_id")
    if (not isinstance(fingerprint, str) or not _FINGERPRINT.fullmatch(fingerprint)
            or receipt.get("fingerprint") != fingerprint
            or not isinstance(token, str) or not _ATTEMPT.fullmatch(token)
            or not isinstance(supplier_id, str) or not _SUPPLIER_ID.fullmatch(supplier_id)
            or receipt.get("state") not in ("completed", "failed")):
        return None
    amount, quote = _amount(receipt.get("actual_rub")), _amount(billing.get("quote_rub"))
    # An over-quote receipt may hold delivery, but does not erase vendor spend.
    return (supplier_id, amount) if quote and amount is not None else None


def verified_image_costs(
    conn: sqlite3.Connection, user_id: str, *, displayed_job_ids: list[str] | None = None,
) -> dict[str, Decimal]:
    """Match one admission, debit and unique supplier receipt per owned image job."""
    if displayed_job_ids is not None:
        if not displayed_job_ids:
            return {}
        if len(displayed_job_ids) > 100:
            raise ValueError("receipt history exceeds the page limit")
        page_filter = "AND j.id IN (SELECT value FROM json_each(?))"
        params = (user_id, json.dumps(displayed_job_ids))
    else:
        page_filter, params = "", (user_id,)
    rows = conn.execute(
        f"""SELECT j.id, a.request_fingerprint, l.delta, l.meta_json
            FROM jobs j JOIN generation_admissions a ON a.job_id=j.id AND a.user_id=j.user_id
            JOIN token_ledger l ON l.user_id=j.user_id
            WHERE j.user_id=? AND j.provider='polza' AND j.mode='text_to_image' {page_filter}
              AND l.reason='generation' AND l.delta<0
              AND CASE WHEN length(l.meta_json)<=65536 AND json_valid(l.meta_json)
                       THEN json_extract(l.meta_json,'$.provider')='polza'
                        AND json_extract(l.meta_json,'$.jobId')=j.id ELSE 0 END""",
        params,
    ).fetchall()
    counts = Counter(row[0] for row in rows)
    costs = {}
    for job_id, fingerprint, delta, raw in rows:
        if counts[job_id] == 1:
            receipt = _read_receipt(raw, job_id=job_id, fingerprint=fingerprint, delta=delta)
            if receipt is not None:
                costs[job_id] = receipt
    if not costs:
        return {}

    supplier_ids = json.dumps(sorted({supplier_id for supplier_id, _ in costs.values()}))
    duplicates = {row[0] for row in conn.execute(
        f"""SELECT json_extract(l.meta_json,'$.{MARKER}.supplier_id') AS supplier_id
            FROM token_ledger l
            WHERE l.reason='generation' AND l.delta<0
              AND CASE WHEN length(l.meta_json)<=65536 AND json_valid(l.meta_json)
                       THEN json_extract(l.meta_json,'$.provider')='polza'
                        AND json_extract(l.meta_json,'$.{MARKER}.supplier_id') IN (SELECT value FROM json_each(?))
                       ELSE 0 END
            GROUP BY 1 HAVING COUNT(*)>1""",
        (supplier_ids,),
    )}
    return {job_id: amount for job_id, (supplier_id, amount) in costs.items() if supplier_id not in duplicates}
