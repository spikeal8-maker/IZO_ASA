from __future__ import annotations

from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from app.services.polza_text_quote import quote_polza_text, settle_polza_text

ROW = {"modelType": "chat", "provider": "polza", "id": "polza:openai/gpt-4o", "currency": "RUB", "inputPerMillionRub": "7.50",
       "outputPerMillionRub": "22.50", "pricingVerified": True, "pricingConditional": False,
       "quotedUnits": None}


def make_quote(**overrides):
    args = {"retail_in_rub": "7.50", "retail_out_rub": "22.50", "credit_rub": "0.20",
            "max_input_tokens": 1000, "max_output_tokens": 500, "max_reserve_milli": 10000}
    return quote_polza_text(ROW, **{**args, **overrides})


def test_reserve_is_upward_rounded_and_input_output_settle_separately():
    q = make_quote()
    assert q.reserve_milli_credits == 94
    assert settle_polza_text(q, prompt_tokens=1000, completion_tokens=500) == 94
    assert settle_polza_text(q, prompt_tokens=1000, completion_tokens=0) == 38  # 37.5
    assert settle_polza_text(q, prompt_tokens=0, completion_tokens=500) == 57  # 56.25
    assert settle_polza_text(q, prompt_tokens=25, completion_tokens=20) == 4  # 3.1875


def test_rates_are_exact_fixed_point_with_up_to_eight_decimals():
    q = make_quote(retail_in_rub="0.00000001", retail_out_rub=Decimal("1E-8"), credit_rub=Decimal("2E-8"))
    assert (q.retail_in_rub, q.retail_out_rub, q.credit_rub) == (1, 1, 2)
    assert settle_polza_text(q, prompt_tokens=1, completion_tokens=1) == 1
    for bad in ("0.000000001", "1E-8", "-1", "+1", " 1", "1.", ".5", "007", "1,5", ""):
        with pytest.raises(ValueError):
            make_quote(retail_in_rub=bad)
    for bad in (Decimal("1E-9"), Decimal("-1"), Decimal("NaN"), 1, 0.25, True, None):
        with pytest.raises(ValueError):
            make_quote(credit_rub=bad)


def test_zero_unknown_and_empty_reserve_fail_closed():
    for bad in ("0", "0.00000000", 5, None, ""):
        with pytest.raises(ValueError):
            make_quote(credit_rub=bad)
    with pytest.raises(ValueError):  # both retail rates zero -> empty product reserve
        make_quote(retail_in_rub="0", retail_out_rub="0")
    assert make_quote(retail_in_rub="0").reserve_milli_credits == 57
    for row in (None, [], {}, dict(ROW, pricingVerified=False), dict(ROW, currency="USD")):
        with pytest.raises(ValueError):
            quote_polza_text(row, retail_in_rub="1", retail_out_rub="1", credit_rub="1",
                             max_input_tokens=1, max_output_tokens=1, max_reserve_milli=10000)


def test_caps_are_strict_ints_within_the_declared_ceilings():
    for caps in ({"max_input_tokens": 262145}, {"max_input_tokens": 0}, {"max_input_tokens": True},
                 {"max_input_tokens": 1000.5}, {"max_output_tokens": 513}, {"max_output_tokens": -1}):
        with pytest.raises(ValueError):
            make_quote(**caps)
    q = make_quote(max_input_tokens=262144, max_output_tokens=512)
    assert (q.max_input_tokens, q.max_output_tokens) == (262144, 512)
    with pytest.raises(ValueError):
        settle_polza_text(q, prompt_tokens=262145, completion_tokens=0)
    with pytest.raises(ValueError):
        settle_polza_text(q, prompt_tokens=0, completion_tokens=513)


def test_quote_is_immutable_and_charge_cannot_be_inflated():
    q = make_quote()
    with pytest.raises(FrozenInstanceError):
        q.retail_in_rub = 1
    with pytest.raises(FrozenInstanceError):
        q.reserve_milli_credits = 10**9
    for bad in (True, -1, 1000.5, "10", None, 1001):
        with pytest.raises(ValueError):
            settle_polza_text(q, prompt_tokens=bad, completion_tokens=0)
    for bad in (True, -1, 500.5, "5", None):
        with pytest.raises(ValueError):
            settle_polza_text(q, prompt_tokens=0, completion_tokens=bad)
    with pytest.raises(TypeError):  # a missing measured count is never estimated
        settle_polza_text(q, prompt_tokens=10)
    rich = quote_polza_text(dict(ROW, inputPerMillionRub="9999.99", outputPerMillionRub="1"),
                            retail_in_rub="7.50", retail_out_rub="22.50", credit_rub="0.20",
                            max_input_tokens=1000, max_output_tokens=500, max_reserve_milli=10000)
    assert rich == q and settle_polza_text(rich, prompt_tokens=25, completion_tokens=20) == 4


def test_supplier_rate_and_budget_are_both_explicit_and_bounded():
    for bad in (dict(ROW, inputPerMillionRub=None), dict(ROW, outputPerMillionRub="bad"),
                dict(ROW, modelType="stt"), dict(ROW, provider="openrouter"),
                dict(ROW, pricingConditional=True), dict(ROW, pricingConditional=None),
                dict(ROW, quotedUnits=[{"unit": "per_request"}]), dict(ROW, quotedUnits=[{"unit": "stt_per_minute"}])):
        with pytest.raises(ValueError):
            quote_polza_text(bad, retail_in_rub="1", retail_out_rub="1", credit_rub="1",
                             max_input_tokens=1, max_output_tokens=1, max_reserve_milli=100)
    for budget in (True, 0, 93, 10**9+1):
        with pytest.raises(ValueError):
            make_quote(max_reserve_milli=budget)
    with pytest.raises(ValueError):
        make_quote(retail_in_rub="999999999999", credit_rub="0.00000001", max_reserve_milli=10**9)
    with pytest.raises(ValueError):
        make_quote(credit_rub=Decimal("0E+999999999"))
    small = dict(ROW, inputPerMillionRub="1E-8", outputPerMillionRub="0E-8")
    assert quote_polza_text(small, retail_in_rub="1", retail_out_rub="1", credit_rub="1",
                            max_input_tokens=1, max_output_tokens=1, max_reserve_milli=10).reserve_milli_credits == 1
