"""Unrouted contract draft for one documented Polza video profile."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import re
from typing import Any

UPSTREAM = "grok-imagine-video-1-5"
PROVIDER = "mie"
RESOLUTION, ASPECT, SECONDS = "480p", "16:9", 1
ENDPOINTS = {"/api/v1/media", "/api/v1/media/:id/operations"}
_PRICE = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,8})?\Z")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
MAX_AGE = timedelta(hours=6)
SMOKE_SUPPLIER_CAP_RUB = Decimal("3.50")


class UnsupportedOffer(ValueError):
    """No known exact vendor price/shape; keep the offer hidden."""


@dataclass(frozen=True)
class ExactVideoQuote:
    clip_rub: Decimal
    highest_known_clip_rub: Decimal
    fingerprint: str


def _amount(raw: Any) -> Decimal:
    if type(raw) is not str or not _PRICE.fullmatch(raw) or Decimal(raw) <= 0:
        raise UnsupportedOffer("VIDEO_PRICE_UNCONFIRMED")
    return Decimal(raw)


def _values(parameters: dict, key: str) -> list:
    branch = parameters.get(key)
    values = branch.get("values") if isinstance(branch, dict) else None
    if not isinstance(values, list):
        raise UnsupportedOffer("VIDEO_PROFILE_UNCONFIRMED")
    return values


def quote(rows: list, *, fetched_at: datetime, now: datetime | None = None) -> ExactVideoQuote:
    current = now or datetime.now(timezone.utc)
    if (fetched_at.tzinfo is None or current.tzinfo is None
            or not timedelta(0) <= current - fetched_at <= MAX_AGE):
        raise UnsupportedOffer("VIDEO_CATALOG_STALE")
    matches = [r for r in rows if isinstance(r,dict) and r.get("id") == UPSTREAM]
    if len(matches) != 1:
        raise UnsupportedOffer("VIDEO_PROFILE_UNCONFIRMED")
    model = matches[0]
    endpoints = model.get("endpoints")
    top = model.get("top_provider")
    parameters = model.get("parameters")
    if (model.get("type") != "video" or not isinstance(top, dict)
            or model.get("disabled") or top.get("disabled")
            or top.get("name") != PROVIDER or not isinstance(parameters, dict)
            or not isinstance(endpoints, list) or not all(type(p) is str for p in endpoints)
            or set(endpoints) != ENDPOINTS or len(endpoints) != len(ENDPOINTS)):
        raise UnsupportedOffer("VIDEO_PROFILE_UNCONFIRMED")
    duration = parameters.get("duration")
    limit = parameters.get("prompt")
    if (RESOLUTION not in _values(parameters,"resolution") or ASPECT not in _values(parameters,"aspect_ratio")
            or not isinstance(duration,dict) or type(duration.get("min")) is not int
            or type(duration.get("max")) is not int or not duration["min"] <= SECONDS <= duration["max"]
            or not isinstance(limit,dict) or limit.get("required") is not True
            or type(limit.get("max_length")) is not int or limit["max_length"] < 1200):
        raise UnsupportedOffer("VIDEO_PROFILE_UNCONFIRMED")
    price = top.get("pricing")
    if (not isinstance(price,dict) or set(price) != {"currency","tiers","unitParam"}
            or price["currency"] != "RUB" or price["unitParam"] != "duration"
            or not isinstance(price["tiers"],list) or len(price["tiers"]) != 3):
        raise UnsupportedOffer("VIDEO_PRICE_UNCONFIRMED")
    tiers = {}
    for tier in price["tiers"]:
        if (not isinstance(tier,dict) or set(tier) != {"conditions","cost_rub"}
                or tier["conditions"] not in ([],["resolution=480p"],["resolution=720p"])):
            raise UnsupportedOffer("VIDEO_PRICE_UNCONFIRMED")
        key = tuple(tier["conditions"])
        if key in tiers:
            raise UnsupportedOffer("VIDEO_PRICE_UNCONFIRMED")
        tiers[key] = _amount(tier["cost_rub"])
    clip = tiers[("resolution=480p",)] * SECONDS
    max_known = max(tiers.values()) * SECONDS
    if max_known > SMOKE_SUPPLIER_CAP_RUB:
        raise UnsupportedOffer("VIDEO_SMOKE_PRICE_ABOVE_CAP")
    payload = (UPSTREAM,PROVIDER,RESOLUTION,ASPECT,SECONDS,str(clip.normalize()),str(max_known.normalize()),
               fetched_at.astimezone(timezone.utc).isoformat())
    fingerprint = sha256(json.dumps(payload,separators=(",",":")).encode()).hexdigest()
    return ExactVideoQuote(clip,max_known,fingerprint)


def wire_body(prompt: str) -> dict:
    if type(prompt) is not str or len(prompt) > 1200 or _CTRL.search(prompt) or not prompt.strip():
        raise ValueError("VIDEO_PROMPT_INVALID")
    return {"model":UPSTREAM,"async":True,
            "provider":{"only":[PROVIDER],"allow_fallbacks":False,"max_price":{"request":3.5}},
            "input":{"prompt":prompt.strip(),"resolution":RESOLUTION,"aspect_ratio":ASPECT,"duration":SECONDS}}
