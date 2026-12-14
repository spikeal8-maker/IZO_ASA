"""One admission and debit per account and command. Polling never resubmits."""
from __future__ import annotations

import json
import re
from contextlib import closing
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import HTTPException

from . import polza_studio as policy, polza_settlement

MODES = {"tts":"speech", "stt":"transcription", "chat":"studio_chat", "classification":"classification", "embedding":"embedding", "video": "studio_image_to_video", "3d": "text_to_3d", "music": "text_to_audio", "image": "studio_image"}


def job_id(owner, key):
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{16,96}", key):
        raise HTTPException(422, "POLZA_STUDIO_KEY")
    return "pzs_" + policy.digest([owner, key])[:40]


def read(conn, owner, ident):
    row = conn.execute("SELECT id,status,prompt_original,settings_json FROM jobs "
                       "WHERE user_id=? AND id=? AND provider='polza' AND id GLOB 'pzs_*'", (owner, ident)).fetchone()
    if not row:
        return None
    data = json.loads(row[3])
    return dict(id=row[0], status=row[1], prompt=row[2], **data)


def visible(job):
    return {key: job[key] for key in ("id","status","prompt","model","kind","tokens","files","answer","retailRub","settled") if key in job}


def replay(conn, owner, ident, intent):
    saved = read(conn, owner, ident)
    if saved and saved["intent"] != intent:
        raise HTTPException(409, "POLZA_STUDIO_COMMAND_CHANGED")
    return saved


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


def history(connect, owner):
    with closing(connect()) as conn:
        keys = conn.execute("SELECT id FROM jobs WHERE user_id=? AND provider='polza' AND id GLOB 'pzs_*' "
                            "ORDER BY created_at DESC LIMIT 25", (owner,)).fetchall()
        return [visible(read(conn, owner, key[0])) for key in keys]
