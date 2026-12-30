"""Unrouted worker composition: persisted admission to one owned gallery row."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import re
import sqlite3

from ..integrations.polza_video_wire import MediaContractError
from .generation_admission import generation_request_fingerprint
from .polza_video_admission import (
    OwnedVideo, _owned, _read_marker, _unique_pairs, _write, claim_submit, remember_supplier_id,
)
from ..services.polza_video_offer import ExactVideoQuote, SMOKE_SUPPLIER_CAP_RUB
from .polza_video_studio import MODEL, Request, Sale, VideoStudioError, _rub
from ..integrations.polza_video_uds import VerifiedArtifact

JOB = re.compile(r"video_[0-9a-f]{32}\Z")
MAY_FINISH = frozenset({"queued","pending","in_progress"})
RECEIPT = "polzaVideoReceiptV1"
NATIVE = "polzaVideoNativeReceiptV1"


@dataclass(frozen=True)
class Saved:
    owned: OwnedVideo
    quote: ExactVideoQuote
    prompt: str
    mark: dict | None
    status: str
    created_at: str
    ledger: str
    meta: dict


def _read(conn, owner, job) -> Saved:
    if type(job) is not str or not JOB.fullmatch(job):
        raise ValueError("VIDEO_JOB_INVALID")
    row = conn.execute(
        "SELECT j.prompt_original,j.settings_json,j.created_at,a.request_fingerprint,l.meta_json "
        "FROM jobs j JOIN generation_admissions a ON a.job_id=j.id AND a.user_id=j.user_id "
        "JOIN token_ledger l ON l.user_id=j.user_id "
        "WHERE j.id=? AND j.user_id=? AND j.provider='polza' AND j.mode='text_to_video' "
        "AND l.reason='generation' AND l.delta<0 "
        "AND CASE WHEN json_valid(l.meta_json) THEN json_extract(l.meta_json,'$.jobId')=? ELSE 0 END LIMIT 2",
        (job,owner,job),
    ).fetchall()
    if len(row) != 1:
        raise ValueError("VIDEO_ADMISSION_MISMATCH")
    prompt, raw_settings, created, fingerprint, raw_meta = row[0]
    if any(type(x) is not str or len(x) > 65536 for x in (raw_settings,raw_meta)):
        raise ValueError("VIDEO_ADMISSION_MISMATCH")
    settings, meta = (json.loads(x,object_pairs_hook=_unique_pairs) for x in (raw_settings,raw_meta))
    try:
        billing = meta["billing"]
        charged, retail, supplier_fp = billing["quote_rub"], billing["retail_rub"], billing["supplier_quote"]
        clip = Decimal(charged)
        if _rub(clip) != charged or clip > SMOKE_SUPPLIER_CAP_RUB or _rub(Decimal(retail)) != retail:
            raise ValueError("VIDEO_PRICE_INVALID")
        credits = settings["tokenCost"]
        quote = ExactVideoQuote(clip,SMOKE_SUPPLIER_CAP_RUB,supplier_fp)
        public = Sale(quote,Decimal(retail),credits).public()
        snapshot = Request(prompt).snapshot(public["fingerprint"])
        if (settings.get("polzaVideoAdmission") != snapshot or settings.get("model") != MODEL
                or generation_request_fingerprint(snapshot) != fingerprint):
            raise ValueError("VIDEO_SNAPSHOT_INVALID")
    except (KeyError, AttributeError, ArithmeticError, TypeError, RecursionError, ValueError):
        raise ValueError("VIDEO_ADMISSION_MISMATCH") from None
    owned = OwnedVideo(job,owner,fingerprint,MODEL,clip,credits)
    state, ledger, checked_meta = _owned(conn,owned)
    return Saved(owned,quote,prompt,_read_marker(checked_meta,owned),state,created,ledger,checked_meta)


def _native_amount(cost):
    try:
        return _rub(cost)
    except VideoStudioError:
        return None


def _observe_native_cost(connect, record, supplier_id, amount):
    """Record a native cost once, without touching charge or delivery."""
    with _write(connect) as conn:
        status, ledger, meta = _owned(conn, record.owned)
        if status not in MAY_FINISH or RECEIPT in meta:
            return False  # A racing settlement may have finished it.
        mark = _read_marker(meta, record.owned)
        if mark is None or mark.get("supplier_id") != supplier_id:
            raise ValueError("VIDEO_NATIVE_RECEIPT_CONFLICT")
        existing = meta.get(NATIVE)
        if NATIVE in meta:
            if (type(existing) is not dict or set(existing) != {"supplier_id", "cost_rub", "observed_at"}
                    or type(existing["observed_at"]) is not str or existing["supplier_id"] != supplier_id
                    or existing["cost_rub"] != amount):
                raise ValueError("VIDEO_NATIVE_RECEIPT_CONFLICT")
            return True  # Exact replay is idempotent: no write.
        body = json.dumps({**meta, NATIVE: {"supplier_id": supplier_id, "cost_rub": amount,
                                            "observed_at": datetime.now(timezone.utc).isoformat()}},
                          ensure_ascii=False, allow_nan=False)
        if len(body) > 65536:
            raise ValueError("VIDEO_NATIVE_RECEIPT_CONFLICT")
        if conn.execute("UPDATE token_ledger SET meta_json=? WHERE id=? AND user_id=?",
                        (body, ledger, record.owned.user_id)).rowcount != 1:
            raise ValueError("VIDEO_NATIVE_RECEIPT_CONFLICT")
        return True


def _settle(connect, before, supplier_id, native_cost, file, proof, evict):
    """No upsert: existing/deleted gallery rows must never be recreated."""
    txn = before.owned
    amount = _rub(native_cost)
    if (native_cost > before.quote.clip_rub or type(proof) is not VerifiedArtifact
            or type(proof.size) is not int or proof.size <= 0
            or not re.fullmatch(r"[a-f0-9]{64}",proof.digest)):
        raise ValueError("VIDEO_SETTLEMENT_UNVERIFIED")
    with _write(connect) as conn:
        live = conn.execute("SELECT status FROM jobs WHERE id=? AND user_id=? AND provider='polza' AND mode='text_to_video'",
                            (txn.job_id,txn.user_id)).fetchone()
        if live is not None and live[0] == "completed":
            return "completed"
        after = _read(conn,txn.user_id,txn.job_id)
        if (after.owned != txn or after.status not in MAY_FINISH
                or not after.mark or after.mark.get("supplier_id") != supplier_id
                or RECEIPT in after.meta):
            raise ValueError("VIDEO_SETTLEMENT_MISMATCH")
        at = datetime.now(timezone.utc).isoformat()
        gallery = "gallery_" + txn.job_id
        safe = {"model":MODEL,"provider":"polza","duration":1,"resolution":"480p",
                "aspectRatio":"16:9","generateAudio":False,"tokenCost":txn.credits,
                "localFile":file.name,"galleryVideoId":gallery}
        evict(conn,txn.user_id,at)
        conn.execute(
            "INSERT INTO videos(id,user_id,job_id,url,width,height,duration_seconds,aspect_ratio,mode,"
            "provider,prompt_original,settings_json,stored_bytes,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (gallery,txn.user_id,txn.job_id,"/api/video/media/" + txn.job_id,0,0,1,"16:9","text_to_video","polza",
             after.prompt,json.dumps(safe,ensure_ascii=False),proof.size,after.created_at),
        )
        # Keep authorization data in the ledger only after settlement, not in gallery or job output.
        recorded = {**after.meta, RECEIPT:{"cost_rub":amount,"artifact_sha256":proof.digest,
                    "artifact_bytes":proof.size,"recorded_at":at}}
        wire = json.dumps(recorded,ensure_ascii=False,allow_nan=False)
        if len(wire) > 65536:
            raise ValueError("VIDEO_SETTLEMENT_MISMATCH")
        conn.execute("UPDATE token_ledger SET meta_json=? WHERE id=? AND user_id=?",
                     (wire,after.ledger,txn.user_id))
        conn.execute("UPDATE jobs SET status='completed',progress=100,error_message=NULL,settings_json=?,completed_at=? "
                     "WHERE id=? AND user_id=?", (json.dumps(safe,ensure_ascii=False),at,txn.job_id,txn.user_id))
    return "completed"


async def tick(connect, owner, job, *, media, directory: Path, evict):
    """The existing owned status endpoint can trigger one bounded tick."""
    with closing(connect()) as conn:
        state = conn.execute("SELECT status FROM jobs WHERE id=? AND user_id=? AND provider='polza' AND mode='text_to_video'",
                             (job,owner)).fetchone()
        if state is None:
            raise ValueError("VIDEO_ADMISSION_MISMATCH")
        if state[0] not in MAY_FINISH:
            return state[0]
        record = _read(conn,owner,job)
    if record.status not in MAY_FINISH:
        return record.status
    marked_id = (record.mark or {}).get("supplier_id")
    if record.mark is not None and marked_id is None:
        return "unknown_hold"
    grant = None
    if marked_id is None:
        if record.status != "queued" or not await media.ready():
            return "awaiting_readiness"
        # Let a pre-dispatch DB error expire the scheduler lease. A later
        # reader still checks the committed marker before sending anything.
        permit = claim_submit(connect,record.owned)
        if permit.action == "hold":
            return "unknown_hold"
        marked_id, grant = permit.supplier_id, permit.grant
    try:
        if marked_id is not None:
            status = await media.poll(marked_id)
        else:
            status = await media.submit(record.prompt, cap=record.quote.clip_rub)
            if not remember_supplier_id(connect,record.owned,grant=grant,supplier_id=status.id):
                return "unknown_hold"
    except (MediaContractError, sqlite3.Error):
        return "awaiting_provider" if marked_id else "unknown_hold"
    if status.state in {"pending","processing"}:
        return "awaiting_provider"
    if status.state != "completed":
        return "receipt_review"
    # Keep the verified native cost durable before any artifact or settlement branch;
    # held results keep the observation without settling, repricing or delivery.
    amount = _native_amount(status.cost_rub)
    if amount is None:
        return "receipt_review"
    if not _observe_native_cost(connect,record,status.id,amount):
        return "receipt_review"
    if status.cost_rub > record.quote.clip_rub:
        return "receipt_review"
    file = directory / (record.owned.job_id + ".mp4")
    try:
        proof = await media.store(status,record.quote,file)
    except MediaContractError:
        return "awaiting_artifact"
    return _settle(connect,record,status.id,status.cost_rub,file,proof,evict)
