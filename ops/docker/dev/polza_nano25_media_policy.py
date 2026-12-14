"""Nano worker sidecar policy. Import only in a separately mounted, default-off relay."""
from decimal import Decimal
import json
import re

MODEL = "google/gemini-2.5-flash-image"
HOST = "polza-nano25-relay.invalid"
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
ID = re.compile(r"aig_[A-Za-z0-9_-]{1,96}|gen_[0-9]{8,32}")


def _pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("NANO25_DUPLICATE_JSON_FIELD")
    return result


def _reject(_):
    raise ValueError("NANO25_NONFINITE_JSON")


def validate_nano25_post(body: bytes, *, approved_rub: Decimal) -> bytes:
    if (type(approved_rub) is not Decimal or not approved_rub.is_finite() or not 0 < approved_rub <= 10
            or approved_rub.as_tuple().exponent < -2 or not 0 < len(body) <= 8192):
        raise ValueError("NANO25_CAP_INVALID")
    value = json.loads(body, parse_float=Decimal, parse_int=Decimal, object_pairs_hook=_pairs, parse_constant=_reject)
    if (type(value) is not dict or set(value) != {"model", "input", "async", "provider"}
            or value["model"] != MODEL or value["async"] is not True):
        raise ValueError("NANO25_WIRE_INVALID")
    inp, route = value["input"], value["provider"]
    if (type(inp) is not dict or set(inp) != {"prompt", "aspect_ratio"} or inp["aspect_ratio"] != "1:1"
            or not isinstance(inp["prompt"], str) or not 1 <= len(inp["prompt"]) <= 1200
            or not inp["prompt"].strip() or inp["prompt"] != inp["prompt"].strip() or CONTROL.search(inp["prompt"])
            or type(route) is not dict or set(route) != {"only", "allow_fallbacks", "require_parameters", "max_price"}
            or route["only"] != ["mie"] or route["allow_fallbacks"] is not False or route["require_parameters"] is not True):
        raise ValueError("NANO25_WIRE_INVALID")
    inp["prompt"].encode("utf-8", "strict")
    caps = route["max_price"]
    if (type(caps) is not dict or set(caps) != {"image", "request"}
            or any(type(cap) is not Decimal or cap != approved_rub for cap in caps.values())):
        raise ValueError("NANO25_CAP_INVALID")
    return body


def allow_artifact(payload: dict, *, known_id: str, approved_rub: Decimal) -> None:
    """Extra gate before the existing relay's exact status URL validator and binary proxy."""
    if (type(known_id) is not str or not ID.fullmatch(known_id) or not isinstance(payload, dict)
            or payload.get("id") != known_id or payload.get("object") != "media.generation"
            or payload.get("model") != MODEL or payload.get("status") != "completed"):
        raise ValueError("NANO25_NATIVE_RECEIPT_REQUIRED")
    usage = payload.get("usage")
    if (type(usage) is not dict or type(usage.get("output_units")) is not int or usage["output_units"] != 1
            or type(usage.get("cost_rub")) not in (str, int, Decimal)):
        raise ValueError("NANO25_NATIVE_RECEIPT_REQUIRED")
    try:
        paid = Decimal(usage["cost_rub"])
    except ArithmeticError:
        raise ValueError("NANO25_NATIVE_RECEIPT_REQUIRED") from None
    if not paid.is_finite() or not 0 <= paid <= approved_rub or paid.as_tuple().exponent < -8:
        raise ValueError("NANO25_NATIVE_RECEIPT_REQUIRED")
