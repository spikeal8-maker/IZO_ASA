"""Admin-only image prices with optimistic concurrency and shared runtime validation."""
from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from hashlib import sha256
import json
from sqlite3 import Connection

from . import polza_image_quote as quotes
from .polza_catalog import PolzaCatalogError
from .polza_media_access import PLANS as _PLANS

_FIELDS = ("retailRub", "creditRub", "supplierCapRub")
DEFAULT = {"enabled": False, "plans": [], **dict.fromkeys(_FIELDS, "")}


class ImagePolicyError(ValueError):
    def __init__(self, code: str, *, status_code: int = 422):
        self.code, self.status_code = code, status_code
        super().__init__(code)


def _policy(raw: object) -> dict:
    if not isinstance(raw, dict) or set(raw) != set(DEFAULT) or type(raw["enabled"]) is not bool:
        raise ImagePolicyError("POLZA_IMAGE_CONFIG_INVALID")
    plans = raw["plans"]
    if not isinstance(plans, list) or len(plans) > len(_PLANS) or any(type(p) is not str or p not in _PLANS for p in plans):
        raise ImagePolicyError("POLZA_IMAGE_CONFIG_INVALID")
    if len(set(plans)) != len(plans) or (raw["enabled"] and not plans):
        raise ImagePolicyError("POLZA_IMAGE_CONFIG_INVALID")
    result = {"enabled": raw["enabled"], "plans": [p for p in _PLANS if p in plans]}
    for field in _FIELDS:
        value = raw[field]
        if value == "" and not raw["enabled"]:
            result[field] = ""
            continue
        try:
            result[field] = format(quotes._amount(value).normalize(), "f")
        except ValueError:
            raise ImagePolicyError("POLZA_IMAGE_CONFIG_INVALID") from None
    if all(result[f] for f in ("retailRub", "supplierCapRub")) and Decimal(result["supplierCapRub"]) > Decimal(result["retailRub"]):
        raise ImagePolicyError("POLZA_IMAGE_CAP_ABOVE_RETAIL")
    return result


def read_policy(conn: Connection, *, model_id: str = quotes.MODEL_ID) -> dict:
    key = _model_key(model_id)
    row = conn.execute("SELECT value_json FROM admin_settings WHERE key=?", (key,)).fetchone()
    raw = row[0] if row else ""
    if type(raw) is not str or len(raw) > 4000:
        raise ImagePolicyError("POLZA_IMAGE_CONFIG_INVALID", status_code=503)
    try:
        data = _policy(json.loads(raw)) if row else {"enabled": False, "plans": [], **dict.fromkeys(_FIELDS, "")}
    except (ValueError, RecursionError):
        raise ImagePolicyError("POLZA_IMAGE_CONFIG_INVALID", status_code=503) from None
    from . import polza_auto_prices as auto
    if data["enabled"] and auto.enabled():
        try:
            supplier, _, _ = quotes.supplier_image_quote(conn, model_id=model_id)
            price, _, cap = quotes.current_image_prices(conn, data, supplier)
            if supplier <= cap:
                data["retailRub"] = format(price.normalize(), "f")
                raw += "|" + data["retailRub"]
        except (ValueError, PolzaCatalogError):
            pass
    return {"revision": sha256(raw.encode("utf-8")).hexdigest(), "policy": data, "model": model_id}


def _model_key(model_id: str) -> str:
    try:
        return quotes.image_policy_key(model_id)
    except ValueError as exc:
        raise ImagePolicyError(str(exc)) from None


def save_policy(conn: Connection, payload: object, *, now_iso: str, audit: Callable[[dict], None],
                model_id: str = quotes.MODEL_ID) -> dict:
    """Must share a transaction with the caller's admin audit writer."""
    if not conn.in_transaction:
        raise RuntimeError("The image-policy writer transaction is required.")
    if not isinstance(payload, dict) or set(payload) != {"revision", "policy"}:
        raise ImagePolicyError("POLZA_IMAGE_CONFIG_INVALID")
    key = _model_key(model_id)
    previous = read_policy(conn, model_id=model_id)
    if payload["revision"] != previous["revision"]:
        raise ImagePolicyError("POLZA_IMAGE_CONFIG_STALE", status_code=409)
    raw_policy = payload["policy"]
    from . import polza_auto_prices as auto
    if auto.enabled() and previous["policy"]["enabled"] and isinstance(raw_policy, dict):
        # A tariff-only edit must not persist the live price as a new manual
        # price or reduce the owner's original supplier cap on a price drop.
        if all(raw_policy.get(k) == previous["policy"][k] for k in _FIELDS):
            stored = conn.execute("SELECT value_json FROM admin_settings WHERE key=?", (key,)).fetchone()
            raw_policy = {**raw_policy, "retailRub": json.loads(stored[0])["retailRub"]}
    policy = _policy(raw_policy)
    conn.execute("SAVEPOINT image_policy_admin")
    try:
        frozen = json.dumps(policy, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        conn.execute(
            "INSERT INTO admin_settings(key,value_json,updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,updated_at=excluded.updated_at",
            (key, frozen, now_iso),
        )
        if policy["enabled"]:
            try:
                quotes.quote_image(conn, plan=policy["plans"][0], model_id=model_id)
            except ValueError as exc:
                raise ImagePolicyError(str(exc)) from None
        audit(policy)
        current = read_policy(conn, model_id=model_id)
        conn.execute("RELEASE image_policy_admin")
        return current
    except BaseException:
        conn.execute("ROLLBACK TO image_policy_admin")
        conn.execute("RELEASE image_policy_admin")
        raise
