"""Offline Polza text receipt: actual vendor RUB or explicitly unknown."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from ..integrations.polza import PolzaTransportError, extract_polza_actual_cost_rub

_MONEY = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,3})?", re.ASCII)
_REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", re.ASCII)
_MAX_RUB = 10**12
_MAX_TOKENS = 10**12


def _bounded_cost(value: object) -> Decimal | None:
    if type(value) is int and -_MAX_RUB <= value <= _MAX_RUB:
        return Decimal(value)
    if type(value) is str and len(value) <= 64 and _MONEY.fullmatch(value):
        try:
            value = Decimal(value)
        except InvalidOperation:
            return None
    if type(value) is not Decimal or not value.is_finite():
        return None
    _, digits, exponent = value.as_tuple()
    if len(digits) > 64 or not -64 <= exponent <= 12 or not 0 <= value <= _MAX_RUB:
        return None
    return value


def _exact_plain(value: Decimal) -> str | None:
    if value.is_zero():
        return "0"
    digits = value.as_tuple().digits
    exp = value.as_tuple().exponent
    length = len(digits)
    while digits[length - 1] == 0:
        length -= 1
        exp += 1
    if exp < -8:
        return None
    # The tuple has already been bounded; this does not use a rounding context.
    return format(Decimal((0, digits[:length], exp)), "f")


def _reference(value: object) -> str | None:
    if type(value) is str and not value.lower().startswith(("pza_", "sk-", "bearer")) and _REFERENCE.fullmatch(value):
        return value
    return None


def _tokens(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= _MAX_TOKENS else None


def build_polza_text_receipt(payload: Any) -> dict[str, Any]:
    """Normalize documented provider usage. Float is not lossless; decode JSON as Decimal."""
    data = payload if isinstance(payload, dict) else {}
    usage = data.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    receipt = {
        "provider": "polza", "currency": "RUB", "status": "unknown", "actualCostRub": None,
        "providerRequestId": _reference(data.get("id")),
        "promptTokens": _tokens(usage.get("prompt_tokens")),
        "completionTokens": _tokens(usage.get("completion_tokens")),
        "reason": "actual_cost_missing",
    }
    costs: dict[str, Decimal] = {}
    for field in ("cost_rub", "cost"):
        value = usage.get(field)
        if value is not None:
            bounded = _bounded_cost(value)
            if bounded is None:
                return {**receipt, "reason": "actual_cost_invalid"}
            costs[field] = bounded
    if not costs:
        return receipt
    try:
        actual = extract_polza_actual_cost_rub({"usage": costs})
    except PolzaTransportError as exc:
        reason = "actual_cost_conflict" if exc.code == "POLZA_COST_CONFLICT" else "actual_cost_invalid"
        return {**receipt, "reason": reason}
    amount = _exact_plain(actual) if actual is not None else None
    if amount is None:
        return {**receipt, "reason": "actual_cost_unrepresentable"}
    return {**receipt, "status": "actual", "actualCostRub": amount, "reason": None}

