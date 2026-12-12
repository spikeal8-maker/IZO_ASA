"""Fail-closed, single-image Polza RUB quote from the actual supplier catalogue."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
from hashlib import sha256
import json
import re
from sqlite3 import Connection

from .polza_catalog import catalog_state

MODEL_ID = "polza:bytedance/seedream-4"
SETTINGS_KEY = "polza_image_retail_v1"
MAX_AGE = timedelta(hours=6)
PLANS = {"mini", "plus", "pro", "business", "admin"}
_MONEY = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,8})?\Z")


def _amount(value: object) -> Decimal:
    if type(value) is not str or not _MONEY.fullmatch(value):
        raise ValueError("POLZA_IMAGE_UNVERIFIED_PRICE")
    result = Decimal(value)
    if not result:
        raise ValueError("POLZA_IMAGE_UNVERIFIED_PRICE")
    return result


@dataclass(frozen=True)
class ImageQuote:
    supplier_rub: Decimal
    retail_rub: Decimal
    tokens: int
    catalog_revision: int
    observed_at: str
    account_scope: str | None = None

    @property
    def fingerprint(self) -> str:
        data = self.ledger_snapshot() | {"tokens": self.tokens}
        if self.account_scope is not None:
            data["account_scope_v1"] = self.account_scope
        return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

    def ledger_snapshot(self) -> dict[str, object]:
        return {
            "provider": "polza", "model_id": MODEL_ID, "currency": "RUB",
            "quote_rub": format(self.supplier_rub.normalize(), "f"),
            "retail_rub": format(self.retail_rub.normalize(), "f"),
            "unit": "image", "catalog_revision": self.catalog_revision, "observed_at": self.observed_at,
        }


def published_image_policy(conn: Connection) -> dict[str, object]:
    row = conn.execute("SELECT value_json FROM admin_settings WHERE key=?", (SETTINGS_KEY,)).fetchone()
    if not row:
        raise ValueError("POLZA_IMAGE_DISABLED")
    try:
        policy = json.loads(row[0])
    except (ValueError, TypeError, RecursionError):
        raise ValueError("POLZA_IMAGE_CONFIG_INVALID") from None
    if (not isinstance(policy, dict) or set(policy) != {"enabled", "plans", "retailRub", "creditRub", "supplierCapRub"}
            or policy["enabled"] is not True):
        raise ValueError("POLZA_IMAGE_DISABLED")
    plans = policy["plans"]
    if not isinstance(plans, list) or not plans or len(plans) > len(PLANS) or any(type(p) is not str or p not in PLANS for p in plans):
        raise ValueError("POLZA_IMAGE_CONFIG_INVALID")
    return policy


def quote_image(conn: Connection, *, plan: str, now: datetime | None = None) -> ImageQuote:
    """One explicit model, one unit, confirmed RUB; values are not trusted from a user request."""
    policy = published_image_policy(conn)
    if plan not in policy["plans"]:
        raise ValueError("POLZA_IMAGE_PLAN_UNAVAILABLE")
    retail, credit, cap = map(_amount, (policy["retailRub"], policy["creditRub"], policy["supplierCapRub"]))
    supplier, revision, observed = supplier_image_quote(conn, now=now)
    if supplier > retail or supplier > cap:
        raise ValueError("POLZA_IMAGE_ABOVE_CONFIGURED_PRICE")
    tokens = int((retail / credit).to_integral_value(rounding=ROUND_CEILING))
    if not 1 <= tokens <= 10000:
        raise ValueError("POLZA_IMAGE_RETAIL_CAP")
    return ImageQuote(supplier, retail, tokens, revision, observed)


def supplier_image_quote(conn: Connection, *, now: datetime | None = None) -> tuple[Decimal, int, str]:
    """Get a fresh supplier price without enabling or reserving a job."""
    snap = catalog_state(conn)
    try:
        observed = datetime.fromisoformat(snap["fetchedAt"])
        age = (now or datetime.now(timezone.utc)) - observed
    except (ValueError, TypeError, OverflowError):
        raise ValueError("POLZA_IMAGE_CATALOG_STALE") from None
    if snap["lastError"] is not None or not timedelta(0) <= age <= MAX_AGE:
        raise ValueError("POLZA_IMAGE_CATALOG_STALE")
    candidates = [m for m in snap["rows"] if m.get("id") == MODEL_ID]
    if len(candidates) != 1:
        raise ValueError("POLZA_IMAGE_UNVERIFIED_PRICE")
    model = candidates[0]
    units = model.get("quotedUnits")
    if model.get("pricingConditional") is not False or (
        model.get("provider"), model.get("upstreamId"), model.get("modelType"), model.get("currency")
    ) != ("polza", "bytedance/seedream-4", "image", "RUB"):
        raise ValueError("POLZA_IMAGE_UNVERIFIED_PRICE")
    if (not isinstance(units, list) or len(units) != 1 or not isinstance(units[0], dict)
            or units[0].get("unit") != "per_request"):
        raise ValueError("POLZA_IMAGE_UNVERIFIED_PRICE")
    supplier = _amount(units[0].get("amount"))
    return supplier, snap["revision"], snap["fetchedAt"]
