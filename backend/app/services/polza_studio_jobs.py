"""One admission and debit per account and command. Polling never resubmits."""
from __future__ import annotations

import json
import re
from contextlib import closing
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

from fastapi import HTTPException

from . import polza_studio as policy, polza_settlement

MODES = {"tts":"speech", "stt":"transcription", "chat":"studio_chat", "classification":"classification", "embedding":"embedding", "video": "studio_image_to_video", "3d": "text_to_3d", "music": "text_to_audio", "image": "studio_image"}


def job_id(owner, key):
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{16,96}", key):
        raise HTTPException(422, "POLZA_STUDIO_KEY")
    return "pzs_" + policy.digest([owner, key])[:40]


def _decode(row):
    return dict(id=row[0], status=row[1], prompt=row[2], **json.loads(row[3]))


def read(conn, owner, ident):
    row = conn.execute("SELECT id,status,prompt_original,settings_json FROM jobs "
                       "WHERE user_id=? AND id=? AND provider='polza' AND id GLOB 'pzs_*'", (owner, ident)).fetchone()
    return _decode(row) if row else None


def visible(job):
    return {key: job[key] for key in ("id","status","prompt","model","kind","tokens","files","answer","retailRub","settled") if key in job}


def replay(conn, owner, ident, intent):
    saved = read(conn, owner, ident)
    if saved and saved["intent"] != intent:
        raise HTTPException(409, "POLZA_STUDIO_COMMAND_CHANGED")
    return saved


def recover(conn, owner):
    # A previous process may have died after committing the hold. Do not retry the POST.
    now=datetime.now(timezone.utc)
    cutoff=(now-timedelta(minutes=5)).isoformat()
    conn.execute("UPDATE jobs SET status='review' WHERE user_id=? AND provider='polza' "
                 "AND id GLOB 'pzs_*' AND status='processing' AND created_at<?",
                 (owner,(now-timedelta(hours=24)).isoformat()))
    conn.execute("UPDATE jobs SET status='review' WHERE user_id=? AND provider='polza' "
                 "AND id GLOB 'pzs_*' AND status='submitting' AND created_at<?",(owner,cutoff))


def resolve_review(conn, ident, reference, supplier_cost):
    from ..billing.generation_accounting import refund_generation_tokens
    row=conn.execute("SELECT user_id FROM jobs WHERE provider='polza' AND id=?", (ident,)).fetchone()
    if not row:
        raise HTTPException(404,"POLZA_STUDIO_MISSING")
    owner=row[0]
    recover(conn,owner)
    job=read(conn,owner,ident)
    if job["status"]=="failed" and job.get("resolution")==reference and job.get("polzaCostRub")==supplier_cost:
        return False
    if job["status"]!="review":
        raise HTTPException(409,"POLZA_STUDIO_NOT_IN_REVIEW")
    from decimal import Decimal
    if job.get("polzaCostRub") and Decimal(job["polzaCostRub"])!=Decimal(supplier_cost):
        raise HTTPException(409,"POLZA_STUDIO_COST_CONFLICT")
    # Admin confirmed non-delivery. Return the user's funds, retaining any
    # supplier loss separately for audit. No external refund or paid request.
    if job["price"]["profile"].get("operation"):
        polza_settlement.finish(conn,owner,job,None,job["mode"])
    elif not refund_generation_tokens(conn,ident,reason="polza_studio_nondelivery"):
        raise HTTPException(409,"POLZA_STUDIO_REFUND_CONFLICT")
    data={k:v for k,v in job.items() if k not in ("id","status","prompt")}
    data.update(resolution=reference,settled=True,tokens=0,polzaCostRub=supplier_cost,retailRub="0.00")
    conn.execute("UPDATE jobs SET status='failed',settings_json=?,completed_at=? WHERE id=? AND user_id=?",
                 (json.dumps(data),datetime.now(timezone.utc).isoformat(),ident,owner))
    return True


def admit(connect, owner, ident, body, economy, debit, permits, reconcile=None):
    intent = policy.digest(body)
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        old = replay(conn, owner, ident, intent)
        if old:
            return old, False
        if reconcile:
            user=conn.execute("SELECT internal_user_id FROM users WHERE id=?",(owner,)).fetchone()
            if user and user[0]:
                reconcile(conn,user[0],now=datetime.now(timezone.utc))
        current = policy.available(conn, owner, economy).get(body["model"])
        if not current or policy.public(current, owner)["quote"] != body["quote"]:
            raise HTTPException(409, "POLZA_STUDIO_PRICE_CHANGED")
        if not permits(current):
            raise HTTPException(503, "POLZA_STUDIO_OFFLINE")
        if conn.execute("SELECT 1 FROM jobs WHERE user_id=? AND id GLOB 'pzs_*' "
                        "AND status IN ('submitting','processing','review')", (owner,)).fetchone():
            raise HTTPException(409, "POLZA_STUDIO_IN_PROGRESS")
        mode=MODES[current["kind"]]
        if current["kind"]=="3d" and body.get("uploads"):
            mode="image_to_3d"
        if current["kind"]=="video" and not body.get("frame") and not body.get("uploads"):
            mode="studio_text_to_video"
        req = SimpleNamespace(provider="polza",mode=mode)
        billing = dict(provider="polza", model_id="polza:" + body["model"], currency="RUB",
                       unit="request", quote_rub=current["cost"], retail_rub=current["retail"])
        if current["profile"].get("operation"):
            polza_settlement.reserve(conn,owner,ident,current["tokens"])
        else:
            charged = debit(conn, owner, current["tokens"], ident, req, billing)
            if charged.get("balance_part") != current["tokens"] or charged.get("daily_part") != 0:
                raise HTTPException(503, "POLZA_STUDIO_ACCOUNTING")
        # A tariff reconciliation during debit must invalidate the entire transaction.
        if policy.available(conn, owner, economy).get(body["model"]) != current:
            raise HTTPException(409, "POLZA_STUDIO_PRICE_CHANGED")
        data = dict(model=body["model"], kind=current["kind"], tokens=current["tokens"], intent=intent,
                    price=current, files=[], supplier=None, mode=mode)
        conn.execute("INSERT INTO jobs(id,user_id,mode,provider,status,progress,prompt_original,settings_json,created_at) "
                     "VALUES (?,?,?,'polza','submitting',5,?,?,?)",
                     (ident, owner, req.mode, body["prompt"], json.dumps(data), datetime.now(timezone.utc).isoformat()))
        return read(conn, owner, ident), True


def checkpoint(connect, owner, ident, state, *, debit=None, **changes):
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        old = read(conn, owner, ident)
        if not old:
            raise HTTPException(404, "POLZA_STUDIO_MISSING")
        if changes.pop("statusFailure",False):
            changes["statusFailures"]=old.get("statusFailures",0)+1
            if changes["statusFailures"]>=6:
                state="review"
        if changes.pop("deliveryFailure",False):
            changes["deliveryAttempts"]=old.get("deliveryAttempts",0)+1
            if changes["deliveryAttempts"]>=3:
                state="review"
        if state=="failed" and old.get("polzaCostRub"):
            state="review"
        if old["status"] in {"completed","failed","review"}:
            return old
        if state in ("completed","failed") and old["price"]["profile"].get("operation"):
            if state=="completed":
                if not changes.get("polzaCostRub"):
                    raise ValueError("missing receipt")
            changes.update(polza_settlement.finish(conn,owner,old,debit,old["mode"],changes.get("polzaCostRub")))
        data = {k: v for k, v in old.items() if k not in ("id", "status", "prompt")} | changes
        conn.execute("UPDATE jobs SET status=?, progress=?, settings_json=?, completed_at=? WHERE user_id=? AND id=?",
                     (state, 100 if state == "completed" else 30, json.dumps(data),
                      datetime.now(timezone.utc).isoformat() if state in ("completed","failed") else None, owner, ident))
        return read(conn, owner, ident)


HISTORY_GROUPS = {
    "image": ("image",), "video": ("video",), "3d": ("3d",),
    "music": ("music", "tts", "stt"), "tools": ("embedding", "classification", "chat"),
}


def history(connect, owner, group=None):
    """Use one SQLite snapshot for the last 25 results and any account-wide lock."""
    if group is not None and group not in HISTORY_GROUPS:
        raise HTTPException(422, "POLZA_STUDIO_HISTORY_GROUP")
    base = ("SELECT id,status,prompt_original,settings_json,created_at FROM jobs "
            "WHERE user_id=? AND provider='polza' AND id GLOB 'pzs_*'")
    order = " ORDER BY created_at DESC, id DESC"
    sql, args = base + order + " LIMIT 25", (owner,)
    if group is not None:
        kinds = HISTORY_GROUPS[group]
        placeholders = ",".join("?" for _ in kinds)
        # A long run of unrelated jobs must not hide a result or an older active job.
        # UNION deduplicates the active job if it is already in this workspace's page.
        sql = (
            f"WITH recent AS ({base} AND CASE WHEN json_valid(settings_json) "
            f"THEN json_extract(settings_json,'$.kind') END IN ({placeholders}){order} LIMIT 25), "
            f"active AS ({base} AND status IN ('processing','submitting','review'){order} LIMIT 1) "
            f"SELECT * FROM recent UNION SELECT * FROM active{order}"
        )
        args = (owner, *kinds, owner)
    with closing(connect()) as conn:
        return [visible(_decode(row)) for row in conn.execute(sql, args)]
