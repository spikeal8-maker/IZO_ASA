"""One balance hold per additional studio job. Caller owns BEGIN IMMEDIATE."""
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING
import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException


def transfer(conn, owner, job, delta, reason):
    changed=conn.execute("UPDATE users SET token_balance=token_balance+? WHERE id=? AND token_balance+?>=0",
                         (delta,owner,delta))
    if changed.rowcount!=1:
        raise HTTPException(402,"POLZA_STUDIO_BALANCE")
    conn.execute("INSERT INTO token_ledger(id,user_id,delta,reason,meta_json,created_at) VALUES(?,?,?,?,?,?)",
                 (str(uuid4()),owner,delta,reason,json.dumps({"jobId":job}),datetime.now(timezone.utc).isoformat()))


def reserve(conn, owner, ident, tokens):
    transfer(conn,owner,ident,-tokens,"polza_studio_hold")


def finish(conn, owner, job, debit, mode, cost=None):
    price=job["price"]
    ident=job["id"]
    held=price["tokens"]
    if job.get("settled") or job["status"] in ("failed","completed"):
        raise ValueError("terminal")
    movements=conn.execute("SELECT reason,delta FROM token_ledger WHERE user_id=? AND "
        "reason IN ('polza_studio_hold','polza_studio_release','generation') "
        "AND CASE WHEN json_valid(meta_json) THEN json_extract(meta_json,'$.jobId') END=?",(owner,ident)).fetchall()
    if [tuple(row) for row in movements]!=[("polza_studio_hold",-held)]:
        raise ValueError("inconsistent hold")
    actual=Decimal(cost or "0")
    if not actual.is_finite() or not 0<=actual<=Decimal(price["cost"]) or (cost is not None and not actual):
        raise ValueError("receipt outside approved range")
    retail=(actual*10000/(10000-price["margin"])).quantize(Decimal("0.01"),rounding=ROUND_CEILING)
    tokens=int((retail/Decimal(price["credit"])).to_integral_value(rounding=ROUND_CEILING))
    if tokens>held:
        raise ValueError("charge exceeds hold")
    transfer(conn,owner,ident,held,"polza_studio_release")
    if tokens:
        billing=dict(provider="polza",model_id="polza:"+job["model"],currency="RUB",unit="request",
                     quote_rub=price["cost"],cost_rub=str(cost),retail_rub=str(retail))
        result=debit(conn,owner,tokens,ident,SimpleNamespace(provider="polza",mode=mode),billing)
        if result.get("balance_part")!=tokens or result.get("daily_part")!=0:
            raise ValueError("invalid balance split")
    return dict(tokens=tokens,settled=True,retailRub=str(retail),polzaCostRub=str(actual))
