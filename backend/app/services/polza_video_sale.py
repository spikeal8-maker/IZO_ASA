"""Read-only, bounded video offer projection and local sale policy draft."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
from hashlib import sha256
import json
import re
from sqlite3 import Connection

from .polza_catalog import PolzaCatalogError, catalog_state
from .polza_video_offer import (
    ASPECT, MAX_AGE, PROVIDER, RESOLUTION, SECONDS, SMOKE_SUPPLIER_CAP_RUB, UPSTREAM,
    ExactVideoQuote, UnsupportedOffer, quote,
)
from .polza_media_access import PLANS
from .polza_video_studio import MODEL, Sale

OBSERVED_FIELD = "izoBoundedVideoPricingV1"
POLICY_KEY = "polza_video_retail_v1"
PRICE = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,8})?\Z")
POLICY_DEFAULT = {"enabled":False,"plans":[],"retailRub":"","creditRub":"","supplierCapRub":""}


def _money(x):
    if type(x) is not str or not PRICE.fullmatch(x) or Decimal(x) <= 0:
        raise ValueError("VIDEO_PRICE_UNCONFIRMED")
    return Decimal(x)


def _decimal_text(x):
    return format(x.normalize(),"f")


def enrich_catalog(raw, normalized):
    """Use only the relay-origin raw rows and add one confirmed profile, no raw vendor body."""
    candidates = [m for m in normalized if m.get("id") == MODEL]
    if len(candidates) != 1 or candidates[0].get("modelType") != "video":
        return normalized
    original = raw.get("data",raw.get("models")) if type(raw) is dict else None
    if type(original) is not list:
        return normalized
    now = datetime.now(timezone.utc)
    try:
        bounded = quote(original,fetched_at=now,now=now)
    except UnsupportedOffer:
        return normalized
    projection = {"provider":PROVIDER,"seconds":SECONDS,"resolution":RESOLUTION,"aspect":ASPECT,
                  "clipRub":_decimal_text(bounded.clip_rub),"maxKnownClipRub":_decimal_text(bounded.highest_known_clip_rub)}
    return [dict(m,**{OBSERVED_FIELD:projection}) if m is candidates[0] else m for m in normalized]


def confirmed_quote(conn: Connection, *, now=None, catalog=None) -> ExactVideoQuote:
    state = catalog_state(conn) if catalog is None else catalog
    try:
        observed = datetime.fromisoformat(state["fetchedAt"])
        age = (now or datetime.now(timezone.utc)) - observed
    except (ValueError,TypeError,OverflowError):
        raise ValueError("VIDEO_CATALOG_STALE") from None
    if state["lastError"] is not None or not timedelta(0) <= age <= MAX_AGE:
        raise ValueError("VIDEO_CATALOG_STALE")
    candidates = [m for m in state["rows"] if m.get("id") == MODEL]
    if len(candidates) != 1 or candidates[0].get("modelType") != "video":
        raise ValueError("VIDEO_PRICE_UNCONFIRMED")
    proof = candidates[0].get(OBSERVED_FIELD)
    if (type(proof) is not dict or set(proof)!={"provider","seconds","resolution","aspect","clipRub","maxKnownClipRub"}
            or proof["provider"] != PROVIDER or type(proof["seconds"]) is not int or proof["seconds"] != SECONDS
            or proof["resolution"] != RESOLUTION or proof["aspect"] != ASPECT):
        raise ValueError("VIDEO_PRICE_UNCONFIRMED")
    clip, max_known = _money(proof["clipRub"]),_money(proof["maxKnownClipRub"])
    if not clip <= max_known <= SMOKE_SUPPLIER_CAP_RUB:
        raise ValueError("VIDEO_PRICE_UNCONFIRMED")
    payload=(UPSTREAM,PROVIDER,RESOLUTION,ASPECT,SECONDS,str(clip.normalize()),str(max_known.normalize()),
             observed.astimezone(timezone.utc).isoformat())
    fingerprint=sha256(json.dumps(payload,separators=(",",":")).encode()).hexdigest()
    return ExactVideoQuote(clip,max_known,fingerprint)


def clean_policy(raw):
    if type(raw) is not dict or set(raw)!=set(POLICY_DEFAULT) or type(raw["enabled"]) is not bool:
        raise ValueError("VIDEO_POLICY_INVALID")
    plans = raw["plans"]
    if (type(plans) is not list or len(plans)>len(PLANS)
            or any(type(p) is not str or p not in PLANS for p in plans)
            or len(set(plans))!=len(plans) or (raw["enabled"] and not plans)):
        raise ValueError("VIDEO_POLICY_INVALID")
    result={"enabled":raw["enabled"],"plans":[p for p in PLANS if p in plans]}
    for field in ("retailRub","creditRub","supplierCapRub"):
        x=raw[field]
        if x=="" and not raw["enabled"]:
            result[field]=""
        else:
            result[field]=_decimal_text(_money(x))
    return result


def _automatic():
    from . import polza_auto_prices as auto
    return auto.enabled() and auto.studio.independent_video()


def _effective_policy(conn, policy, seen):
    from . import polza_auto_prices as auto
    if not policy["enabled"] or not _automatic():
        return policy
    # Keep the operator's supplier ceiling and denomination. Never raise either.
    retail = auto.sale(seen.highest_known_clip_rub, auto.margin(conn), "0.01")
    return policy | {"retailRub": _decimal_text(retail)}


def _saved_policy(conn):
    row=conn.execute("SELECT value_json FROM admin_settings WHERE key=?",(POLICY_KEY,)).fetchone()
    raw=row[0] if row else ""
    if type(raw) is not str or len(raw)>4000:
        raise ValueError("VIDEO_POLICY_INVALID")
    policy = clean_policy(json.loads(raw) if row else POLICY_DEFAULT)
    revision = sha256(raw.encode()).hexdigest()
    return revision, policy


def read_policy(conn):
    revision, policy = _saved_policy(conn)
    if policy["enabled"] and _automatic():
        try:
            policy = _effective_policy(conn, policy, confirmed_quote(conn))
        except (PolzaCatalogError, ValueError):
            pass  # The editor must still be able to disable a stale publication.
    return revision, policy


def local_sale(conn, plan, *, runtime_allow: bool, now=None, catalog=None) -> Sale | None:
    """Runtime readiness and explicit release fence are independent of operator pricing."""
    if runtime_allow is not True:
        return None
    try:
        _, policy = _saved_policy(conn)
        if not policy["enabled"] or plan not in policy["plans"]:
            return None
        seen = confirmed_quote(conn, now=now, catalog=catalog)
        policy = _effective_policy(conn, policy, seen)
        retail, credit, cap=(_money(policy[k]) for k in ("retailRub","creditRub","supplierCapRub"))
        if (not seen.clip_rub <= seen.highest_known_clip_rub <= min(retail, cap)
                or cap > SMOKE_SUPPLIER_CAP_RUB or (not _automatic() and cap > retail)):
            return None
        credits=int((retail/credit).to_integral_value(rounding=ROUND_CEILING))
        if not 1<=credits<=10000:
            return None
        return Sale(seen,retail,credits)
    except (PolzaCatalogError,ValueError,TypeError,RecursionError):
        return None


def write_policy(conn, revision, raw, *, now_iso, audit, now=None):
    if not conn.in_transaction:
        raise RuntimeError("VIDEO_POLICY_REQUIRES_TRANSACTION")
    previous, _=read_policy(conn)
    if type(revision) is not str or revision!=previous:
        raise ValueError("VIDEO_POLICY_STALE")
    policy=clean_policy(raw)
    conn.execute("SAVEPOINT video_policy_draft")
    try:
        conn.execute("INSERT INTO admin_settings(key,value_json,updated_at) VALUES (?,?,?) "
                     "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,updated_at=excluded.updated_at",
                     (POLICY_KEY,json.dumps(policy,ensure_ascii=True,separators=(",",":"),sort_keys=True),now_iso))
        if policy["enabled"] and local_sale(conn,policy["plans"][0],runtime_allow=True,now=now) is None:
            raise ValueError("VIDEO_POLICY_UNCONFIRMED")
        audit(policy)
        current=read_policy(conn)
        conn.execute("RELEASE video_policy_draft")
        return current
    except BaseException:
        conn.execute("ROLLBACK TO video_policy_draft")
        conn.execute("RELEASE video_policy_draft")
        raise
