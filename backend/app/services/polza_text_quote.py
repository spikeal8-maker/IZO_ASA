"""Exact Polza retail RUB rates and customer millitokens, not supplier settlement."""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

# Plain non-negative RUB wire: <= 12 integer digits, <= 8 decimals, no sign/exponent/spaces/leading zeros.
_PLAIN_RUB = re.compile(r"(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,8})?", re.ASCII)
_MAX_RATE = Decimal("1000000000000")
_MAX_RESERVE_MILLI = 10**9
_SCALE = 8
_INPUT_CEILING = 262144
_OUTPUT_CEILING = 512


@dataclass(frozen=True, slots=True)
class PolzaTextQuote:
    """Immutable exact quote: RUB*10**8 fixed-point rates, caps, reserve."""

    retail_in_rub: int
    retail_out_rub: int
    credit_rub: int
    max_input_tokens: int
    max_output_tokens: int
    reserve_milli_credits: int


def _rate_scaled(value: Any, *, supplier: bool = False) -> int | None:
    if supplier and type(value) is str and len(value) <= 12 and re.fullmatch(r"[0-9](?:\.[0-9])?E-[78]", value):
        value = Decimal(value)
    """Exact RUB*10**8 fixed point or None; only bounded plain RUB strings and
    finite non-negative Decimals with <= 8 decimals (catalog wire 1E-8 exact).
    Floats, ints, bools, signed/exponent/over-precision values: rejected."""
    if type(value) is str:
        if len(value) > 32 or _PLAIN_RUB.fullmatch(value) is None:
            return None
        whole, _, frac = value.partition(".")
        return int(whole) * 10**_SCALE + int((frac + "0" * _SCALE)[:_SCALE])
    if type(value) is not Decimal or not value.is_finite():
        return None
    sign, digits, exponent = value.as_tuple()
    if sign or not -_SCALE <= exponent <= 12 or len(digits) > 21 or not value <= _MAX_RATE:
        return None
    return int("".join(map(str, digits))) * 10 ** (exponent + _SCALE)


def _bounded_cap(value: Any, ceiling: int) -> bool:
    return type(value) is int and 1 <= value <= ceiling


def quote_polza_text(
    catalog_row: Any, *, retail_in_rub: Any, retail_out_rub: Any,
    credit_rub: Any, max_input_tokens: Any, max_output_tokens: Any, max_reserve_milli: Any,
) -> PolzaTextQuote:
    """Reserve from explicit retail RUB rates; never substitute the supplier cost."""
    if (
        not isinstance(catalog_row, dict)
        or catalog_row.get("pricingVerified") is not True
        or catalog_row.get("currency") != "RUB"
        or catalog_row.get("modelType") != "chat"
        or catalog_row.get("provider") != "polza"
        or _rate_scaled(catalog_row.get("inputPerMillionRub"), supplier=True) is None
        or _rate_scaled(catalog_row.get("outputPerMillionRub"), supplier=True) is None
        or catalog_row.get("pricingConditional") is not False
        or catalog_row.get("quotedUnits") not in (None, [])
    ):
        raise ValueError("polza_quote_source_unapproved")
    retail_in = _rate_scaled(retail_in_rub)
    retail_out = _rate_scaled(retail_out_rub)
    credit = _rate_scaled(credit_rub)
    if retail_in is None or retail_out is None or credit is None or credit <= 0:
        raise ValueError("polza_quote_rates_invalid")
    if not _bounded_cap(max_input_tokens, _INPUT_CEILING) or not _bounded_cap(max_output_tokens, _OUTPUT_CEILING):
        raise ValueError("polza_quote_caps_invalid")
    if not _bounded_cap(max_reserve_milli, _MAX_RESERVE_MILLI):
        raise ValueError("polza_quote_budget_invalid")
    reserve = -(-(retail_in * max_input_tokens + retail_out * max_output_tokens) // (credit * 1000))
    if not 0 < reserve <= max_reserve_milli:
        raise ValueError("polza_quote_reserve_outside_budget")
    return PolzaTextQuote(retail_in, retail_out, credit, max_input_tokens, max_output_tokens, reserve)


def settle_polza_text(quote: Any, *, prompt_tokens: Any, completion_tokens: Any) -> int:
    """Charge only measured usage at the accepted retail rates, within the reserve."""
    if not isinstance(quote, PolzaTextQuote) or not (
        _bounded_cap(quote.reserve_milli_credits, _MAX_RESERVE_MILLI)
        and _bounded_cap(quote.credit_rub, 10**20)
        and _bounded_cap(quote.max_input_tokens, _INPUT_CEILING)
        and _bounded_cap(quote.max_output_tokens, _OUTPUT_CEILING)
        and all(type(rate) is int and 0 <= rate <= 10**20 for rate in (quote.retail_in_rub, quote.retail_out_rub))
    ):
        raise ValueError("polza_quote_invalid")
    if type(prompt_tokens) is not int or type(completion_tokens) is not int:
        raise ValueError("polza_settle_counts_invalid")
    if not 0 <= prompt_tokens <= quote.max_input_tokens or not 0 <= completion_tokens <= quote.max_output_tokens:
        raise ValueError("polza_settle_counts_out_of_range")
    charge = -(-(quote.retail_in_rub * prompt_tokens + quote.retail_out_rub * completion_tokens) // (quote.credit_rub * 1000))
    if charge > quote.reserve_milli_credits:
        raise ValueError("polza_settle_exceeds_reserve")
    return charge
