"""Trusted Polza retail rules; this document is independent of price drafts."""

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from decimal import Decimal
from sqlite3 import Connection

from ..integrations.polza import polza_public_model_id
from .polza_catalog import PolzaCatalogError, catalog_state

RETAIL_SETTINGS_KEY = "polza_text_retail_v1"
PLANS = ("free", "mini", "plus", "pro", "business", "admin")
PRICE = re.compile(r"(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,8})?")
CAPS = {"maxInputTokens": 262144, "maxOutputTokens": 512, "maxReserveMilli": 1_000_000_000}
RATES = ("retailInRub", "retailOutRub", "creditRub")
_RELAY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._-]{0,199}", re.ASCII)


def relay_allowed_models() -> tuple[str, ...] | None:
    """Canonical routed public ids from the same bounded env list; invalid or unset means off."""
    raw = os.getenv("POLZA_CHAT_RELAY_MODELS", "")
    values = [part.strip() for part in raw.split(",")]
    if not (len(values) <= 16 and len(set(values)) == len(values)
            and all(_RELAY_ID.fullmatch(item) for item in values)):
        return None
    return tuple("polza:" + value for value in values)


def catalog_chat_enabled():
    return os.getenv("IZO_POLZA_CHAT_CATALOG_ENABLED") == "1" and not os.getenv("POLZA_CHAT_RELAY_MODELS", "").strip()


def catalog_chat_id(row):
    model = row.get("upstreamId") or ""
    if (row.get("catalogChatRoute") is True and _RELAY_ID.fullmatch(model)
            and row.get("id") == "polza:"+model and len(model)<=200):
        return row["id"]
    return None


def relay_model_allowed(public_model_id: str, *, row=None) -> bool:
    """Same bounded deployment model list as the private relay; unset means off."""
    if catalog_chat_enabled():
        return row is not None and catalog_chat_id(row) == public_model_id
    routed = relay_allowed_models()
    return routed is not None and public_model_id in routed


def routed_retail_models(conn=None) -> list[str]:
    """Sorted canonical routed ids, only when the deployment list validates."""
    if conn is not None and catalog_chat_enabled():
        state = catalog_state(conn)
        return sorted(mid for item in state["rows"] if (mid:=catalog_chat_id(item))) if not state["lastError"] else []
    routed = relay_allowed_models()
    return sorted(routed) if routed is not None else []



class PolzaRetailAdminError(RuntimeError):
    def __init__(self, code: str, *, status_code: int = 422):
        self.code, self.status_code = code, status_code
        super().__init__(code)


def _canonical_model(model_id):
    try:
        if type(model_id) is str and model_id == polza_public_model_id(model_id):
            return model_id
    except ValueError:
        pass
    raise PolzaRetailAdminError("POLZA_RETAIL_INVALID_MODEL_ID")


def _validated_entry(entry):
    if not isinstance(entry, dict) or set(entry) != {"enabled", "plans", *CAPS, *RATES}:
        raise PolzaRetailAdminError("POLZA_RETAIL_INVALID_ENTRY")
    enabled, plans = entry["enabled"], entry["plans"]
    if (type(enabled) is not bool or not isinstance(plans, list) or len(plans) > len(PLANS)
            or any(type(plan) is not str or plan not in PLANS for plan in plans)
            or len(set(plans)) != len(plans) or (enabled and not plans)):
        raise PolzaRetailAdminError("POLZA_RETAIL_INVALID_PLANS")
    if any(type(entry[k]) is not int or not 1 <= entry[k] <= ceiling for k, ceiling in CAPS.items()):
        raise PolzaRetailAdminError("POLZA_RETAIL_INVALID_CAP")
    if any(type(entry[key]) is not str or not PRICE.fullmatch(entry[key]) for key in RATES):
        raise PolzaRetailAdminError("POLZA_RETAIL_INVALID_PRICE")
    ri, ro, credit = (int(Decimal(entry[key]) * 10**8) for key in RATES)
    if credit <= 0:
        raise PolzaRetailAdminError("POLZA_RETAIL_INVALID_PRICE")
    numerator = ri * entry["maxInputTokens"] + ro * entry["maxOutputTokens"]
    if not 0 < numerator <= entry["maxReserveMilli"] * credit * 1000:
        raise PolzaRetailAdminError("POLZA_RETAIL_RESERVE_OUTSIDE_BUDGET")
    return entry


def _supplier_rate(value):
    if type(value) is not str or not (PRICE.fullmatch(value) or re.fullmatch(r"[0-9](?:\.[0-9])?E-[78]", value)):
        raise PolzaRetailAdminError("POLZA_RETAIL_CATALOG_UNPRICED")
    return Decimal(value)


def assert_supplier_floor(row, entry):
    if not isinstance(row, dict):
        raise PolzaRetailAdminError("POLZA_RETAIL_CATALOG_MISSING")
    if (row.get("provider") != "polza" or row.get("modelType") != "chat" or row.get("currency") != "RUB"
            or row.get("pricingVerified") is not True or row.get("pricingConditional") is not False
            or row.get("quotedUnits") not in (None, [])):
        raise PolzaRetailAdminError("POLZA_RETAIL_CATALOG_UNVERIFIED")
    if (Decimal(entry["retailInRub"]) < _supplier_rate(row.get("inputPerMillionRub"))
            or Decimal(entry["retailOutRub"]) < _supplier_rate(row.get("outputPerMillionRub"))):
        raise PolzaRetailAdminError("POLZA_RETAIL_BELOW_SUPPLIER")


def _canonical_json(doc):
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _revision_hash(doc):
    return hashlib.sha256(_canonical_json(doc).encode("utf-8")).hexdigest()


def _read_saved(conn: Connection):
    row = conn.execute("SELECT value_json FROM admin_settings WHERE key=?", (RETAIL_SETTINGS_KEY,)).fetchone()
    try:
        doc = json.loads(row[0]) if row is not None else {}
        if not isinstance(doc, dict) or len(doc) > 3000:
            raise ValueError
        for model_id, entry in doc.items():
            _canonical_model(model_id)
            _validated_entry(entry)
    except (ValueError, TypeError, RecursionError, PolzaRetailAdminError):
        raise PolzaRetailAdminError("POLZA_RETAIL_CORRUPT", status_code=503) from None
    return _revision_hash(doc), doc


def price_projection(conn: Connection, *, catalog=None):
    from . import polza_auto_prices as auto
    rev, rows = _read_saved(conn)
    if not (catalog_chat_enabled() and auto.enabled()):
        return rev, rows, None
    effective, accepted = auto.effective_chat(conn, rows, catalog=catalog)
    return _revision_hash([rev, effective, sorted(accepted)]), effective, accepted


def read_retail(conn: Connection):
    rev, rows, _ = price_projection(conn)
    return rev, rows


def _expand_quick_entry(entry, existing, economy):
    """Reuse an existing policy or derive a bounded first one from IZO economics."""
    prices = [entry.get(key) for key in ("retailInRub", "retailOutRub")]
    if any(type(value) is not str or not PRICE.fullmatch(value) for value in prices):
        raise PolzaRetailAdminError("POLZA_RETAIL_INVALID_PRICE")
    if existing is not None:
        full = {**existing, **entry}
    else:
        try:
            # Uses the same normalized project token value as the text catalogue.
            credit = Decimal(str(economy()["tokenRub"]))
            if not credit.is_finite() or not Decimal("0.01") <= credit <= Decimal(100000):
                raise ValueError
            credit_value = format(credit.quantize(Decimal("0.00000001")).normalize(), "f")
        except (ValueError, KeyError, TypeError, ArithmeticError):
            raise PolzaRetailAdminError("POLZA_RETAIL_ECONOMY_UNAVAILABLE", status_code=503) from None
        full = {**entry, "creditRub": credit_value, "maxInputTokens": CAPS["maxInputTokens"],
                "maxOutputTokens": CAPS["maxOutputTokens"], "maxReserveMilli": 0}
    numerator = sum(int(Decimal(value) * 10**8) * full[cap]
                    for value, cap in zip(prices, ("maxInputTokens", "maxOutputTokens"), strict=True))
    denominator = int(Decimal(full["creditRub"]) * 10**8) * 1000
    full["maxReserveMilli"] = max(full["maxReserveMilli"], (numerator + denominator - 1) // denominator)
    return full


def write_retail(conn: Connection, *, revision, model_id, entry, actor, request, record_audit_fn, economy=None):
    current, displayed = read_retail(conn)
    # Never persist derived prices for other models when one row is edited.
    _, rows = _read_saved(conn)
    if revision != current:
        raise PolzaRetailAdminError("POLZA_RETAIL_STALE", status_code=409)
    model_id = _canonical_model(model_id)
    if isinstance(entry, dict) and set(entry) == {"enabled", "plans", "retailInRub", "retailOutRub"}:
        entry = _expand_quick_entry(entry, displayed.get(model_id), economy)
    entry = _validated_entry(entry)
    if entry["enabled"]:
        if not catalog_chat_enabled() and not relay_model_allowed(model_id):
            raise PolzaRetailAdminError("POLZA_RETAIL_MODEL_NOT_ROUTED")
        try:
            catalog = catalog_state(conn)
        except PolzaCatalogError:
            raise PolzaRetailAdminError("POLZA_RETAIL_CATALOG_UNAVAILABLE", status_code=503) from None
        if catalog.get("lastError") is not None:
            raise PolzaRetailAdminError("POLZA_RETAIL_CATALOG_UNAVAILABLE", status_code=503)
        supplier = next((row for row in catalog["rows"] if row["id"] == model_id), None)
        if not relay_model_allowed(model_id,row=supplier):
            raise PolzaRetailAdminError("POLZA_RETAIL_MODEL_NOT_ROUTED")
        assert_supplier_floor(supplier, entry)
    if model_id not in rows and len(rows) >= 3000:
        raise PolzaRetailAdminError("POLZA_RETAIL_ROW_LIMIT")
    rows[model_id] = entry
    conn.execute(
        "INSERT INTO admin_settings (key,value_json,updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,updated_at=excluded.updated_at",
        (RETAIL_SETTINGS_KEY, _canonical_json(rows), datetime.now(timezone.utc).isoformat()),
    )
    record_audit_fn(
        conn, "admin_polza_retail_updated", actor_internal_user_id=actor.get("internal_user_id"),
        entity_type="provider_config", entity_id="polza",
        after={"modelId": model_id, "enabled": entry["enabled"], "plans": entry["plans"]}, request=request,
    )
    return read_retail(conn)
