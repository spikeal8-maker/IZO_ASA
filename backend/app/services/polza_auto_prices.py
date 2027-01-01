"""Reprice explicit publications from a fresh snapshot, without rewriting admin settings."""
from __future__ import annotations

import os
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING

from . import polza_studio as studio
from . import polza_retail_admin as retail
from .polza_catalog import catalog_state


def enabled():
    return os.getenv("IZO_POLZA_REFRESH_PUBLISHED_PRICES") == "1"


def margin(conn):
    value = studio.setting(conn, studio.MARGIN, 4000)
    if not 0 <= value < 10000:
        raise ValueError("invalid margin")
    return value


def sale(cost, bps, precision):
    return (cost * 10000 / (10000 - bps)).quantize(Decimal(precision), rounding=ROUND_CEILING)


def _same_video(model, old, current):
    if (current.get("operation") != "video" or current.get("uploads") != []
            or current.get("frame") is not True or current.get("prompt") is not True):
        return False
    # Compare canonical JSON to distinguish booleans from numeric parameters.
    before = {k: v for k, v in old.items() if k != "rateHash"}
    after = {k: v for k, v in current.items() if k != "rateHash"}
    migrations = {"alibaba/wan-3.0": "Alibaba", "alibaba/wan-3.0-prime": "openrouter"}
    if (model in migrations and before.get("route") == migrations[model] and after.get("route") == "falai"
            and before.get("defaults") == {"aspect_ratio": "16:9", "duration": "2", "resolution": "480p"}):
        before = before | {"route": "falai", "defaults": before["defaults"] | {"duration": 2}}
    return studio.digest(before) == studio.digest(after)


def studio_current(model, previous, quote, *, verified_video=False):
    saved = previous.get("quote")
    plans = previous.get("plans")
    return bool(enabled() and quote and previous.get("enabled") is True
                and isinstance(plans, list) and plans and all(plan in studio.PLANS for plan in plans)
                and isinstance(saved, dict) and saved.get("model") == model == quote["model"]
                and saved.get("kind") == quote["kind"] and isinstance(saved.get("profile"), dict)
                and isinstance(quote.get("profile"), dict)
                and _compatible(model, quote["kind"], saved["profile"], quote["profile"], verified_video))


def _compatible(model, kind, old, current, verified_video):
    if kind == "video":
        return (verified_video and studio.independent_video() and _same_video(model, old, current))
    return (kind in ("image", "3d", "chat", "tts", "stt", "music", "classification", "embedding")
            and _same_inputs(old, current))


def _same_inputs(old, current):
    # Only the supplier route, validated defaults and rate fingerprint can
    # move. A change to input limits, modality or uploads needs new approval.
    ignored = {"rateHash", "route", "defaults"}
    return ({k: v for k, v in old.items() if k not in ignored}
            == {k: v for k, v in current.items() if k not in ignored})


def _from_studio(policy, model):
    # Only the historical chat publication can follow its exact id to the
    # verified text endpoint. A catalog selection by itself is never enough.
    saved = policy.get("quote")
    if not isinstance(saved, dict) or saved.get("kind") != "chat" or saved.get("model") != model:
        return None
    if policy.get("enabled") is not True or not policy.get("plans") or not isinstance(policy["plans"], list):
        return None
    if any(plan not in studio.PLANS for plan in policy["plans"]):
        return None
    limit = saved["profile"]["limit"]
    tokens = saved["tokens"]
    if type(limit) is not int or not 1 <= limit <= 1024 or type(tokens) is not int or not 1 <= tokens <= 10000:
        return None
    return dict(enabled=True, plans=policy["plans"], creditRub=saved["credit"],
                maxInputTokens=limit * 4 + 1024, maxOutputTokens=512, maxReserveMilli=tokens * 1000)


def _priced(row, entry, bps):
    incoming, outgoing = (sale(retail._supplier_rate(row.get(k)), bps, "0.00000001")
                          for k in ("inputPerMillionRub", "outputPerMillionRub"))
    result = dict(entry, retailInRub=format(incoming, "f"), retailOutRub=format(outgoing, "f"))
    retail.assert_supplier_floor(row, result)
    # A higher upstream rate must not silently increase the existing reserve.
    credit = retail._supplier_rate(entry["creditRub"])
    budget = credit * entry["maxReserveMilli"] * 1000 - outgoing * entry["maxOutputTokens"]
    if incoming > 0:
        result["maxInputTokens"] = min(entry["maxInputTokens"], int(budget // incoming))
    if result["maxInputTokens"] < 512:
        raise ValueError("insufficient input budget")
    return retail._validated_entry(result)


def effective_chat(conn, saved, *, catalog=None):
    """Return display rows and the ids that also passed current admission checks."""
    result = saved.copy()
    accepted = set()
    if catalog is None:
        catalog = catalog_state(conn)
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(catalog["fetchedAt"])
        bps = margin(conn)
    except (ValueError, KeyError, TypeError, OverflowError):
        return result, accepted
    if catalog["lastError"] is not None or not timedelta(0) <= age <= timedelta(hours=6):
        return result, accepted
    policies = studio.setting(conn, studio.KEY, {})
    counts = Counter(row.get("id") for row in catalog["rows"] if isinstance(row.get("id"), str))
    for row in catalog["rows"]:
        mid = retail.catalog_chat_id(row)
        if not mid or counts[mid] != 1:
            continue
        model = row["upstreamId"]
        try:
            # Even a disabled direct rule overrides the historical Studio plan.
            policy = policies.get(model)
            entry = saved.get(mid)
            if mid not in saved and isinstance(policy, dict):
                entry = _from_studio(policy, model)
            if entry and entry["enabled"]:
                result[mid] = _priced(row, entry, bps)
                accepted.add(mid)
        except (ValueError, TypeError, KeyError, ArithmeticError, retail.PolzaRetailAdminError):
            continue
    return result, accepted


def direct_chat_models(conn, policies, *, catalog):
    """Route the editor with the offer. A saved direct revocation wins on either route."""
    migrated = {row["upstreamId"] for row in catalog["rows"] if retail.catalog_chat_id(row)}
    try:
        _, direct = retail._read_saved(conn)
    except retail.PolzaRetailAdminError:
        direct = {}
    for model, policy in policies.items():
        previous = policy.get("quote") or {}
        if previous.get("kind") == "chat" and "polza:" + model in direct:
            migrated.add(model)
    return migrated


def unambiguous(payload, rows):
    """The normalizer keeps the first id. Exclude conflicting raw duplicates."""
    original, conflicts = {}, set()
    for entry in payload.get("data", payload.get("models", [])):
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            continue
        model = entry["id"].removeprefix("polza:")
        if original.setdefault(model, entry) != entry:
            conflicts.add(model)
    return [row for row in rows if row["upstreamId"] not in conflicts]
