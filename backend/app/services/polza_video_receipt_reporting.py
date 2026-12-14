"""Read the existing Polza video settlement receipt for CRM only."""
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
import json
import re
import sqlite3

from .generation_admission import generation_request_fingerprint
from .polza_image_dispatch import MARKER as IMAGE_MARKER
from .polza_video_admission import MARKER, OwnedVideo, _read_marker, _unique_pairs
from .polza_video_artifact import MAX_MP4_BYTES
from .polza_video_offer import ExactVideoQuote, SMOKE_SUPPLIER_CAP_RUB
from .polza_video_settlement import JOB, RECEIPT
from .polza_video_studio import MODEL, Request, Sale, _rub

_PROOF_SHA = re.compile(r"[a-f0-9]{64}")


def _receipt(row, user_id):
    job_id, fingerprint, prompt, raw_settings, completed, delta, raw_meta = row
    if not JOB.fullmatch(job_id) or any(type(raw) is not str or len(raw)>65536 for raw in (raw_settings, raw_meta)):
        return None
    try:
        settings, meta = (json.loads(raw, object_pairs_hook=_unique_pairs) for raw in (raw_settings, raw_meta))
        billing, proof = meta["billing"], meta[RECEIPT]
        quote, retail, amount = (Decimal(raw) for raw in (billing["quote_rub"], billing["retail_rub"], proof["cost_rub"]))
        owned = OwnedVideo(job_id, user_id, fingerprint, MODEL, quote, -delta)
        expected = {"provider": "polza", "model_id": MODEL, "currency": "RUB",
                    "unit": "video", "quote_rub": owned.billing_quote()}
        if (any(billing.get(key) != value for key, value in expected.items())
                or meta.get("provider") != "polza" or meta.get("jobId") != job_id
                or type(meta.get("daily_part")) is not int or meta["daily_part"] != 0
                or type(meta.get("balance_part")) is not int or meta["balance_part"] != owned.credits
                or type(settings.get("tokenCost")) is not int or settings["tokenCost"] != owned.credits
                or settings.get("model") != MODEL or settings.get("provider") != "polza"
                or quote > SMOKE_SUPPLIER_CAP_RUB or _rub(retail) != billing["retail_rub"]
                or _rub(amount) != proof["cost_rub"] or amount > quote):
            return None
        sale = Sale(ExactVideoQuote(quote, SMOKE_SUPPLIER_CAP_RUB, billing["supplier_quote"]), retail, owned.credits)
        snapshot = Request(prompt).snapshot(sale.public()["fingerprint"])
        if generation_request_fingerprint(snapshot) != fingerprint:
            return None
        dispatch = _read_marker(meta, owned)
        if not dispatch or "supplier_id" not in dispatch:
            return None
        if set(proof) != {"cost_rub", "artifact_sha256", "artifact_bytes", "recorded_at"}:
            return None
        recorded = proof["recorded_at"]
        if (recorded != completed or datetime.fromisoformat(recorded).utcoffset() != timedelta(0)
                or not _PROOF_SHA.fullmatch(proof["artifact_sha256"])
                or type(proof["artifact_bytes"]) is not int or not 64 <= proof["artifact_bytes"] <= MAX_MP4_BYTES):
            return None
        return dispatch["supplier_id"], amount
    except (ArithmeticError, AttributeError, KeyError, TypeError, RecursionError, ValueError):
        return None


def verified_video_costs(
    conn: sqlite3.Connection, user_id: str, *, displayed_job_ids: list[str] | None = None,
) -> dict[str, Decimal]:
    """Attribute completed video receipts without touching the original debit."""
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
        f"""SELECT j.id, a.request_fingerprint, j.prompt_original, j.settings_json,
                   j.completed_at, l.delta, l.meta_json
            FROM jobs j JOIN generation_admissions a ON a.job_id=j.id AND a.user_id=j.user_id
            JOIN token_ledger l ON l.user_id=j.user_id
            WHERE j.user_id=? AND j.provider='polza' AND j.mode='text_to_video'
              AND j.status='completed' {page_filter}
              AND l.reason='generation' AND l.delta<0
              AND CASE WHEN length(l.meta_json)<=65536 AND json_valid(l.meta_json)
                       THEN json_extract(l.meta_json,'$.jobId')=j.id ELSE 0 END""",
        params,
    ).fetchall()
    counts = Counter(row[0] for row in rows)
    costs = {}
    for row in rows:
        if counts[row[0]] == 1 and (receipt := _receipt(row, user_id)) is not None:
            costs[row[0]] = receipt
    if not costs:
        return {}

    supplier_ids = {supplier_id for supplier_id, _ in costs.values()}
    ids = json.dumps(sorted(supplier_ids))
    found = Counter()
    for video_id, image_id in conn.execute(
        f"""SELECT json_extract(l.meta_json,'$.{MARKER}.supplier_id'),
                   json_extract(l.meta_json,'$.{IMAGE_MARKER}.supplier_id')
            FROM token_ledger l
            WHERE l.reason='generation' AND l.delta<0
              AND CASE WHEN length(l.meta_json)<=65536 AND json_valid(l.meta_json)
                       THEN json_extract(l.meta_json,'$.provider')='polza' AND (
                            json_extract(l.meta_json,'$.{MARKER}.supplier_id') IN (SELECT value FROM json_each(?))
                         OR json_extract(l.meta_json,'$.{IMAGE_MARKER}.supplier_id') IN (SELECT value FROM json_each(?)))
                       ELSE 0 END""",
        (ids, ids),
    ):
        found.update(value for value in (video_id, image_id) if isinstance(value, str) and value in supplier_ids)
    return {job_id: amount for job_id, (supplier_id, amount) in costs.items() if found[supplier_id] == 1}
