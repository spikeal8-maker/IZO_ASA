"""Supplier catalog display rates. Never used for an effective consumer quote."""
from __future__ import annotations

import re
from decimal import Decimal

from ..integrations.polza import _rub_amount

# Increment when new catalogue-only observation fields must be populated promptly.
OBSERVATION_VERSION = 3

_FIELDS = ("prompt_per_million", "completion_per_million", "image_input_per_million",
           "image_output_per_million", "audio_per_million", "internal_reasoning_per_million",
           "request_per_thousand", "web_search_per_thousand", "input_audio_cache_per_million",
           "input_cache_read_per_million", "input_cache_write_per_million",
           "per_request", "video_per_second", "tts_per_million_characters", "stt_per_minute")
_ALREADY_LISTED = frozenset({"per_request", "video_per_second", "tts_per_million_characters", "stt_per_minute"})
_TOKEN_FIELDS = frozenset({"prompt_per_million", "completion_per_million"})
_CONDITION = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}=[A-Za-z0-9._:-]{1,48}\Z")


def _amount(value):
    number = _rub_amount(value)
    if number is None or number >= 10**12 or number.as_tuple().exponent < -8:
        return None
    return format(number, "f") if number else "0"


def _rub_blocks(model):
    top = model.get("top_provider")
    candidates = (top.get("pricing") if isinstance(top, dict) else None, model.get("pricing"))
    return [item for item in candidates if isinstance(item, dict)
            and (item.get("currency") or model.get("currency")) in ("RUB", "RUR")]


def _scalar_rate(blocks, unit):
    amounts = [_amount(block[unit]) for block in blocks if unit in block and block[unit] is not None]
    if not amounts or any(value is None for value in amounts):
        return None
    return amounts[0] if all(Decimal(value) == Decimal(amounts[0]) for value in amounts) else None


def _agreed_tiers(blocks):
    observed = [list(_tiers(block)) for block in blocks if "tiers" in block and block["tiers"] is not None]
    if not observed or not observed[0]:
        return []
    def signature(rates):
        return {(rate["unit"], tuple(sorted(rate["conditions"])), Decimal(rate["amount"])) for rate in rates}
    return observed[0] if all(signature(rates) == signature(observed[0]) for rates in observed) else []


def _tiers(pricing):
    scale = ("tier_input_output_duration" if pricing.get("billingUnit") == "input_output_duration"
             else "tier_duration" if pricing.get("unitParam") == "duration"
             else "tier_max_images" if pricing.get("unitParam") == "max_images"
             else "tier_parameter")
    tiers = pricing.get("tiers")
    if not isinstance(tiers, list):
        return
    for tier in tiers[:64]:
        if not isinstance(tier, dict):
            continue
        conditions = tier.get("conditions")
        amount = _amount(tier.get("cost_rub"))
        if (amount is not None and isinstance(conditions, list) and len(conditions) <= 8
                and all(isinstance(v, str) and _CONDITION.fullmatch(v) for v in conditions)):
            yield {"unit": scale, "amount": amount, "conditions": conditions}


_NANO_3 = "google/gemini-nano-banana-3"
_IMAGE_SIZES = ("1K", "2K", "4K", "8K")


def _image_resolution_example(model, pricing, supplemental):
    """Preview for one catalogued text-to-image output, never a dispatch quote."""
    top = model.get("top_provider")
    parameters = model.get("parameters")
    endpoints = model.get("endpoints")
    if (model.get("id") != _NANO_3 or model.get("type") != "image"
            or not isinstance(top, dict) or top.get("name") != "mie"
            or len(pricing) != 1 or pricing[0] is not top.get("pricing")
            or set(pricing[0]) != {"currency", "tiers"} or pricing[0]["currency"] != "RUB"
            or not isinstance(endpoints, list) or sorted(str(item) for item in endpoints) != [
                "/api/v1/images/generations", "/api/v1/media"]
            or not isinstance(parameters, dict)):
        return None
    size = parameters.get("image_resolution")
    values = size.get("values") if isinstance(size, dict) else None
    if not isinstance(values, list) or sorted(str(item) for item in values) != sorted(_IMAGE_SIZES):
        return None
    tiers = pricing[0]["tiers"]
    if not isinstance(tiers, list) or len(tiers) != len(_IMAGE_SIZES) + 1 or len(supplemental) != len(tiers):
        return None
    conditions = {tuple(entry["conditions"]): entry["amount"] for entry in supplemental}
    expected = [("image_resolution=" + item,) for item in _IMAGE_SIZES]
    if set(conditions) != {(), *expected} or any(Decimal(conditions[key]) <= 0 for key in expected):
        return None
    return {"route": "mie", "mode": "text_to_image", "refs": 0,
            "rates": [{"resolution": key[0].split("=")[1], "amount": conditions[key]} for key in expected]}


def _video_duration_example(model, pricing, supplemental):
    """Pure reference for Grok MIE duration pricing, never an admission."""
    if model.get("id") != "grok-imagine-video-1-5" or model.get("type") != "video":
        return None
    top, params, endpoints = model.get("top_provider"), model.get("parameters"), model.get("endpoints")
    if (not isinstance(top, dict) or top.get("name") != "mie"
            or len(pricing) != 1 or pricing[0] is not top.get("pricing")
            or set(pricing[0]) != {"currency", "tiers", "unitParam"}
            or pricing[0]["currency"] != "RUB" or pricing[0]["unitParam"] != "duration"
            or not isinstance(endpoints, list) or sorted(str(item) for item in endpoints) != [
                "/api/v1/media", "/api/v1/media/:id/operations"]
            or not isinstance(params, dict) or set(params) != {
                "prompt", "aspect_ratio", "resolution", "duration", "images"}):
        return None
    duration, resolution = params["duration"], params["resolution"]
    if (not isinstance(duration, dict) or not isinstance(resolution, dict)
            or type(duration.get("min")) is not int or type(duration.get("max")) is not int
            or not 1 <= duration["min"] <= duration["max"] <= 120
            or resolution.get("values") not in (["480p", "720p"], ["720p", "480p"])):
        return None
    tiers = pricing[0]["tiers"]
    if not isinstance(tiers, list) or len(tiers) != 3 or len(supplemental) != 3:
        return None
    conditions = {tuple(entry["conditions"]): entry["amount"] for entry in supplemental}
    expected = [("resolution=480p",), ("resolution=720p",)]
    if set(conditions) != {(), *expected} or any(Decimal(conditions[key]) <= 0 for key in expected):
        return None
    return {"route": "mie", "mode": "text_to_video", "refs": 0,
            "minSeconds": duration["min"], "maxSeconds": duration["max"],
            "rates": [{"resolution": key[0].split("=")[1], "rubPerSecond": conditions[key]} for key in expected]}


def _override_rates(blocks):
    overrides = [block["overrides"] for block in blocks if "overrides" in block]
    if not overrides or not isinstance(overrides[0], list) or any(t != overrides[0] for t in overrides):
        return
    for rule in overrides[0][:64]:
        if not isinstance(rule, dict):
            continue
        keys = set(rule).difference(_FIELDS)
        if keys not in ({"min_prompt_tokens"}, {"utc_start", "utc_end"}):
            continue
        if not all(type(rule[k]) is int and 0 <= rule[k] < 10**12 for k in keys):
            continue
        for unit in _FIELDS:
            amount = _amount(rule.get(unit))
            if amount is not None:
                yield {"unit": unit, "amount": amount,
                       "conditions": [f"{k}={rule[k]}" for k in sorted(keys, reverse=True)]}


def with_catalog_supplier_rates(payload, normalized):
    """Keep supplemental observations distinct from quotedUnits and all sale logic."""
    raw_by_id = {}
    for model in payload.get("data", payload.get("models", [])):
        if isinstance(model, dict) and isinstance(model.get("id"), str):
            raw_by_id.setdefault(model["id"].removeprefix("polza:"), model)
    for row in normalized:
        row["catalogObservationVersion"] = OBSERVATION_VERSION
        raw = raw_by_id.get(row["upstreamId"], {})
        blocks = _rub_blocks(raw)
        if (row.get("modelType")=="chat" and row.get("outputModalities")==["text"]
                and raw.get("endpoints")==["/api/v1/chat/completions"] and not raw.get("disabled")
                and isinstance(raw.get("top_provider"),dict) and not raw["top_provider"].get("disabled") and len(blocks)==1
                and row.get("pricingVerified") and not row.get("pricingConditional") and not row.get("quotedUnits")
                and not any(k in blocks[0] for k in ("internal_reasoning_per_million","tiers","overrides"))):
            row["catalogChatRoute"] = True
        normalized_units = {entry["unit"] for entry in row.get("quotedUnits") or []}
        known_pair = row.get("pricingVerified") is True
        supplemental = []
        for unit in _FIELDS:
            if (unit in _TOKEN_FIELDS and known_pair
                    or unit in _ALREADY_LISTED and unit in normalized_units and not row.get("pricingConditional")):
                continue
            amount = _scalar_rate(blocks, unit)
            if amount is not None:
                supplemental.append({"unit": unit, "amount": amount, "conditions": []})
        supplemental.extend(_agreed_tiers(blocks))
        supplemental.extend(_override_rates(blocks))
        if supplemental:
            row["catalogSupplierRates"] = supplemental
            example = _image_resolution_example(raw, blocks, supplemental)
            if example is not None:
                row["catalogResolutionExample"] = example
            video = _video_duration_example(raw, blocks, supplemental)
            if video is not None:
                row["catalogVideoDurationExample"] = video
    return normalized
