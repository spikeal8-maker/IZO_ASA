"""Additional Polza media profiles. Only validated supplier rows may become offers."""
from __future__ import annotations

import os
import hashlib
import json
import re
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_CEILING
from fastapi import HTTPException

from .polza_catalog import catalog_state
from .polza_media_access import PLANS, audiences

EXISTING = {"bytedance/seedream-4", "google/gemini-2.5-flash-image"}
TRIPO = "tripo3d/h3.1"
VIDEO = "grok-imagine-video-1-5"
MEDIA_ID = re.compile(r"[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*){0,3}", re.ASCII | re.I)
KEY = "polza_studio_policy_v1"
MARGIN = "polza_target_margin_bps_v1"


def money(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,8})?", value) or Decimal(value) <= 0:
        raise ValueError("unverified price")
    return Decimal(value)


def supplier_cost(model, block):
    if block.get("currency") != "RUB":
        raise ValueError
    if model != "tripo3d/h3.1":
        if set(block) != {"currency", "per_request"}:
            raise ValueError
        return money(block["per_request"])
    # The only input sent for Tripo H3.1 is prompt. No paid options or image.
    if set(block) != {"currency", "tiers"} or not isinstance(block["tiers"], list):
        raise ValueError
    known = {"quad=true", "geometry_quality=detailed", "texture_quality=detailed", "texture=false", "pbr=false"}
    prices = {}
    for tier in block["tiers"]:
        if set(tier) != {"conditions", "cost_rub"} or not isinstance(tier["conditions"], list):
            raise ValueError
        key = tuple(sorted(tier["conditions"]))
        if key in prices or not set(key) <= known:
            raise ValueError
        prices[key] = money(tier["cost_rub"])
    return prices[()]


def enrich(raw, normalized):
    records = raw.get("data", raw.get("models", []))
    for row in normalized:
        model = row.get("upstreamId")
        kind = row.get("modelType")
        if model == VIDEO and kind == "video" and row.get("izoBoundedVideoPricingV1"):
            matches = [item for item in records if isinstance(item,dict) and item.get("id")==VIDEO]
            if len(matches)==1:
                params = matches[0].get("parameters")
                images = params.get("images") if isinstance(params,dict) else None
                if isinstance(images,dict) and images.get("min")==0 and type(images.get("max")) is int and images["max"]>=1:
                    row["studioImageInput"] = True
            continue
        if (not isinstance(model,str) or not MEDIA_ID.fullmatch(model) or model in EXISTING
                or len(model)>128 or (kind not in ("image","music") and (kind!="3d" or model!=TRIPO))):
            continue
        route = "falai" if model==TRIPO else "mie"
        try:
            record, = [item for item in records if isinstance(item, dict) and item.get("id") == model]
            provider = record["top_provider"]
            if (record["type"] != kind or provider["name"] != route
                    or "/api/v1/media" not in record["endpoints"] or record.get("pricing") is not None
                    or record.get("providers") or record.get("disabled") or provider.get("disabled")):
                continue
            params = provider["parameters"]
            if not isinstance(params,dict) or not params["prompt"].get("required"):
                continue
            limit = params["prompt"]["max_length"]
            if type(limit) is not int or limit < 1:
                continue
            defaults = {}
            for name, spec in params.items():
                if name == "prompt" or not spec.get("required"):
                    continue
                if name not in ("aspect_ratio", "quality") or spec.get("default") != {"aspect_ratio":"1:1","quality":"basic"}[name]:
                    raise ValueError
                defaults[name] = spec["default"]
            if model == TRIPO and any(params[name].get("default") != expected for name,expected in
                    {"quad":False,"pbr":True,"texture":True,"geometry_quality":"standard","texture_quality":"standard"}.items()):
                continue
            cost = supplier_cost(model, provider["pricing"])
            row["studioInput"] = {"defaults":defaults,"limit":min(limit,1024),"route":route}
            row["studioCostRub"] = format(cost, "f")
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    from .polza_profiles import extend
    return extend(raw, normalized)


def setting(conn, key, default):
    row = conn.execute("SELECT value_json FROM admin_settings WHERE key=?", (key,)).fetchone()
    if not row:
        return default
    try:
        value = json.loads(row[0])
        if type(value) is type(default):
            return value
    except (ValueError, TypeError):
        pass
    raise HTTPException(503, "POLZA_STUDIO_POLICY_INVALID")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def prices(conn, economy, *, verified_videos=None, catalog=None, selected=None):
    if catalog is None:
        catalog = catalog_state(conn)
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(catalog["fetchedAt"])
        credit = money(str(economy()["tokenRub"]))
    except (ValueError, KeyError, TypeError, OverflowError):
        return {}
    margin = setting(conn, MARGIN, 4000)
    if catalog["lastError"] or not timedelta(0) <= age <= timedelta(hours=6) or not 0 <= margin < 10000:
        return {}
    result = {}
    for row in catalog["rows"]:
        model = row.get("upstreamId")
        if (not isinstance(model, str) or (selected is not None and model not in selected)
                or model in EXISTING or not MEDIA_ID.fullmatch(model)
                or row.get("id") != "polza:" + model or not row.get("studioInput")):
            continue
        try:
            cost = money(row.get("studioCostRub"))
            if cost > 100000:
                continue
        except ValueError:
            continue
        retail = (cost * 10000 / (10000 - margin)).quantize(Decimal("0.01"), rounding=ROUND_CEILING)
        count = int((retail / credit).to_integral_value(rounding=ROUND_CEILING))
        if not 1 <= count <= 10000:
            continue
        if verified_videos is not None and row.get("studioVideoRateVerified") is True:
            verified_videos.add(model)
        result[model] = dict(model=model, name=row.get("name") or model, kind=row["modelType"], profile=row["studioInput"],
                             cost=format(cost, "f"), retail=format(retail, "f"), tokens=count,
                             credit=str(credit), margin=margin)
    return result


def independent_video():
    return os.getenv("IZO_POLZA_STUDIO_VIDEO_ENABLED") == "1"


def blocked(quote):
    if quote and quote["kind"]=="video":
        from .polza_video_runtime import SALES, admin_runtime_state
        if os.getenv(SALES) != "1":
            return "Продажи видео выключены"
        # Studio jobs use their own transport, history and settlement. Keep the
        # original shared gate unless explicitly provisioned for independent use.
        if independent_video():
            from ..integrations.polza_studio import enabled
            if not enabled():
                return "Обработка видео в Polza Studio выключена"
        elif admin_runtime_state() != "ready":
            return "Видеогенерация не подключена"
        if quote["profile"]["uploads"] and os.getenv("IZO_POLZA_STUDIO_I2V_ENABLED")!="1":
            return "Видео по кадру выключено"
    if quote and quote["kind"]=="chat":
        from .polza_retail_admin import catalog_chat_enabled
        if not catalog_chat_enabled():
            return "Чат из каталога выключен"
    return None


def _project(conn, economy, catalog, policies, selected=None, *, editing=None):
    from . import polza_auto_prices as auto
    verified_videos = set()
    if editing is not None:
        selected = {editing}
    quotes = prices(conn, economy, verified_videos=verified_videos, catalog=catalog, selected=selected)
    migrated = set()
    if auto.enabled() and auto.retail.catalog_chat_enabled():
        if editing is not None:
            # A direct chat rule (including a revocation) wins if either the old
            # or proposed Studio policy is chat. Check before writing, otherwise
            # the next GET can immediately hide a successfully saved row.
            candidate = quotes.get(editing)
            target = policies.get(editing, {})
            if candidate and candidate["kind"] == "chat":
                target = {"quote": candidate}
            policies = {editing: target}
        migrated = auto.direct_chat_models(conn, policies, catalog=catalog)
    return quotes, verified_videos, migrated


def _current(model, previous, quote, verified_video):
    from . import polza_auto_prices as auto
    saved = previous.get("quote")
    # A display rename alone does not revoke publication. Keep the full revision and owner quote.
    current = bool(quote and isinstance(saved, dict) and isinstance(saved.get("name"), str)
                   and isinstance(quote["name"], str)
                   and (saved | {"name": quote["name"]}) == quote)
    return current or auto.studio_current(model, previous, quote, verified_video=verified_video)


def _publications(conn, economy, catalog, *, grants=None):
    """Use one catalog for this evaluation. Never reuse it across a probe or a debit."""
    policies = setting(conn, KEY, {})
    selected = None
    if grants is not None:
        selected = {model for model, rule in policies.items()
                    if rule.get("enabled") is True and any(plan in rule.get("plans", []) for plan in grants)}
        if not selected:
            return
    quotes, verified, migrated = _project(conn, economy, catalog, policies, selected)
    models = set(quotes) | set(policies) if selected is None else selected
    for model in sorted(models - migrated):
        policy = policies.get(model, {})
        quote = quotes.get(model)
        yield model, policy, quote, _current(model, policy, quote, model in verified)


def _admin_row(policy, quote, current):
    return dict(quote=quote, blockedBy=blocked(quote), revision=digest([policy, quote]),
                enabled=policy.get("enabled") is True, plans=policy.get("plans", []),
                current=current)


def admin_rows(conn, economy):
    return {
        model: _admin_row(previous, quote, current)
        for model, previous, quote, current in _publications(conn, economy, catalog_state(conn))
    }


def publish(conn, body, economy):
    return publish_with_row(conn, body, economy)[0]


def publish_with_row(conn, body, economy):
    """Calculate only the edited quote and its response within the caller's write transaction."""
    model, plans, enabled = body.get("model"), body.get("plans"), body.get("enabled")
    if (set(body) != {"model", "plans", "enabled", "revision"} or not isinstance(model, str)
            or not MEDIA_ID.fullmatch(model) or type(enabled) is not bool or not isinstance(plans, list)
            or any(t not in PLANS for t in plans) or len(plans) != len(set(plans)) or (enabled and not plans)):
        raise HTTPException(422, "POLZA_STUDIO_INVALID_POLICY")
    policies = setting(conn, KEY, {})
    quotes, verified, migrated = _project(conn, economy, catalog_state(conn), policies, editing=model)
    if model in migrated or (model not in quotes and model not in policies):
        raise HTTPException(409, "POLZA_STUDIO_PRICE_UNCONFIRMED")
    quote = quotes.get(model)
    if digest([policies.get(model, {}), quote]) != body["revision"]:
        raise HTTPException(409, "POLZA_STUDIO_PRICE_CHANGED")
    if enabled and not quote:
        raise HTTPException(409, "POLZA_STUDIO_PRICE_UNCONFIRMED")
    policies[model] = dict(plans=plans, enabled=enabled, quote=quote)
    conn.execute("INSERT INTO admin_settings(key,value_json,updated_at) VALUES (?,?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,updated_at=excluded.updated_at",
                 (KEY, json.dumps(policies), datetime.now(timezone.utc).isoformat()))
    current = _current(model, policies[model], quote, model in verified)
    return policies[model], _admin_row(policies[model], quote, current)


def available(conn, owner, economy):
    grants = audiences(conn, owner)
    if not grants:
        return {}
    catalog = catalog_state(conn)
    result = {model: quote for model, _, quote, current in _publications(conn, economy, catalog, grants=grants)
              if current and not blocked(quote)}

    if os.getenv("IZO_POLZA_STUDIO_I2V_ENABLED") == "1" and os.getenv("IZO_POLZA_VIDEO_SALES_ENABLED")=="1":
        from .polza_video_runtime import resolve_sale
        sale = resolve_sale(conn, owner, catalog=catalog)
        if sale and any(row.get("upstreamId")==VIDEO and row.get("studioImageInput") is True
                        for row in catalog["rows"]):
            result[VIDEO] = dict(model=VIDEO,kind="video",name="Grok Imagine 1.5 · 480p · 1 с",
                                 cost=format(sale.supplier.clip_rub,"f"),retail=sale.public()["priceRub"],
                                 tokens=sale.credits,profile={"route":"mie","limit":1024,
                                 "defaults":{"resolution":"480p","duration":1,"aspect_ratio":"16:9"}})
    return result


def public(quote, owner):
    profile = quote["profile"]
    info={k:quote[k] for k in ("model","name","kind","tokens","retail")}
    if profile.get("operation"):
        info.update(metered=True,uploads=profile["uploads"],promptRequired=profile["prompt"],
                    defaults=profile["defaults"],frameAllowed=profile["frame"] and os.getenv("IZO_POLZA_STUDIO_I2V_ENABLED")=="1")
    return info | {"quote":digest([quote,owner]),"limit":profile["limit"]}
