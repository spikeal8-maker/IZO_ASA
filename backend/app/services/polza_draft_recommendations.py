"""Pure exact supplier quote validation for optional draft recommendation saves."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re

_SCALE = 100_000_000
_BPS = 10_000
_MAX = 999_999_999 * _SCALE
_SCALED = re.compile(r"(?:0|[1-9][0-9]{0,16})\Z")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_FIELDS = frozenset({"modelId", "basisPoints", "supplierIn", "supplierOut"})


class RecommendationError(ValueError):
    """Fixed public detail string only."""


def parse_recommendations(value):
    """Fail closed on stale quotes, malformed records and duplicate IDs."""
    if not isinstance(value, list) or len(value) > 120:
        raise RecommendationError("POLZA_INVALID_RECOMMENDATIONS")
    seen = set()
    for item in value:
        if not isinstance(item, dict) or set(item) != _FIELDS:
            raise RecommendationError("POLZA_INVALID_RECOMMENDATIONS")
        model, bps = item["modelId"], item["basisPoints"]
        if (type(model) is not str or not _MODEL.fullmatch(model) or model.lower() in seen
                or type(bps) is not int or not 0 <= bps < _BPS):
            raise RecommendationError("POLZA_INVALID_RECOMMENDATIONS")
        for field in ("supplierIn", "supplierOut"):
            price = item[field]
            if type(price) is not str or not _SCALED.fullmatch(price) or int(price) > _MAX:
                raise RecommendationError("POLZA_INVALID_RECOMMENDATIONS")
        seen.add(model.lower())
    return value


def _scaled(value):
    if type(value) is not str or not 1 <= len(value) <= 48:
        return None
    try:
        price = Decimal(value)
        if not price.is_finite() or not 0 <= price <= 999_999_999 or price.as_tuple().exponent < -8:
            return None
        return int(price * _SCALE)
    except (InvalidOperation, ValueError):
        return None


def _eligible(row):
    return (
        row is not None and row.get("currency") == "RUB" and row.get("group") == "text"
        and row.get("modelType") == "chat" and row.get("pricingVerified") is True
        and row.get("pricingConditional") is False and row.get("quotedUnits") in (None, [])
    )


def _retail(cost, bps):
    remaining = _BPS - bps
    amount = (cost * _BPS + remaining - 1) // remaining
    return amount if amount <= _MAX else None


def require_current_recommendations(snapshot, rows, recommendations):
    """Check inside the same immediate transaction that will save the draft."""
    if snapshot.get("lastError") is not None:
        raise RecommendationError("POLZA_RECOMMENDATION_STALE")
    source = {r.get("upstreamId"): r for r in snapshot["rows"]}
    drafts = {r["modelId"]: r for r in rows}
    for item in recommendations:
        identifier = item["modelId"]
        row = source.get(identifier)
        if not _eligible(row):
            raise RecommendationError("POLZA_RECOMMENDATION_STALE")
        quoted = (_scaled(row.get("inputPerMillionRub")), _scaled(row.get("outputPerMillionRub")))
        if quoted != (int(item["supplierIn"]), int(item["supplierOut"])):
            raise RecommendationError("POLZA_RECOMMENDATION_STALE")
        draft = drafts.get(identifier)
        if draft is None:
            raise RecommendationError("POLZA_INVALID_RECOMMENDATIONS")
        expected = tuple(_retail(price, item["basisPoints"]) for price in quoted)
        if None in expected or expected != (_scaled(draft["priceIn"]), _scaled(draft["priceOut"])):
            raise RecommendationError("POLZA_INVALID_RECOMMENDATIONS")
