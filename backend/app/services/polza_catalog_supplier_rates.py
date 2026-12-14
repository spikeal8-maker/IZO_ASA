"""Supplier catalog display rates. Never used for an effective consumer quote."""
from __future__ import annotations

import re

from ..integrations.polza import _rub_amount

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


def _rub_block(model):
    top = model.get("top_provider")
    candidates = (top.get("pricing") if isinstance(top, dict) else None, model.get("pricing"))
    return next((item for item in candidates if isinstance(item, dict)
                 and (item.get("currency") or model.get("currency")) in ("RUB", "RUR")), {})


def _tiers(pricing):
    scale = ("tier_input_output_duration" if pricing.get("billingUnit") == "input_output_duration"
             else "tier_duration" if pricing.get("unitParam") == "duration"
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


def with_catalog_supplier_rates(payload, normalized):
    """Keep supplemental observations distinct from quotedUnits and all sale logic."""
    raw_by_id = {}
    for model in payload.get("data", payload.get("models", [])):
        if isinstance(model, dict) and isinstance(model.get("id"), str):
            raw_by_id.setdefault(model["id"].removeprefix("polza:"), model)
    for row in normalized:
        pricing = _rub_block(raw_by_id.get(row["upstreamId"], {}))
        normalized_units = {entry["unit"] for entry in row.get("quotedUnits") or []}
        known_pair = row.get("pricingVerified") is True
        supplemental = []
        for unit in _FIELDS:
            if (unit in _TOKEN_FIELDS and known_pair
                    or unit in _ALREADY_LISTED and unit in normalized_units and not row.get("pricingConditional")):
                continue
            amount = _amount(pricing.get(unit))
            if amount is not None:
                supplemental.append({"unit": unit, "amount": amount, "conditions": []})
        supplemental.extend(_tiers(pricing))
        if supplemental:
            row["catalogSupplierRates"] = supplemental
    return normalized
