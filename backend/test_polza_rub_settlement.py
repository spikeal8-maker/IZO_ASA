"""RUB request-cost resolution for Polza AI (POLZA-RUB-SETTLEMENT-001).

Pure offline contract tests for polza_request_cost_rub: actual cost_rub wins
with zero valid, missing/invalid cost is never an actual zero, ambiguous cost
fails closed without an estimate fallback, verified catalog prices only ever
produce a marked estimate, and cache cost is reported as not included rather
than counted from unknown rates as zero. The documented usage fields are
prompt_tokens/completion_tokens/total_tokens/cost_rub/cost (polza-ai/docs
gaidy/chat-completions.mdx); no cache token counters are documented, so none
are invented here.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.integrations.polza import parse_polza_models, polza_request_cost_rub

PRICED_ROW = {
    "id": "polza:openai/gpt-4o",
    "upstreamId": "openai/gpt-4o",
    "currency": "RUB",
    "inputPerMillionRub": "7.50",
    "outputPerMillionRub": "22.50",
    "pricingVerified": True,
}


def test_documented_actual_cost_wins_and_zero_is_valid():
    result = polza_request_cost_rub(usage={"prompt_tokens": 25, "completion_tokens": 20, "total_tokens": 45, "cost_rub": 0.15, "cost": 0.15})
    assert result["status"] == "actual"
    assert result["amount"] == Decimal("0.15")
    assert result["currency"] == "RUB"
    assert result["charged"] is False

    zero = polza_request_cost_rub(usage={"cost_rub": 0})
    assert zero["status"] == "actual"
    assert zero["amount"] == Decimal("0")

    alias = polza_request_cost_rub(usage={"cost": "0.025"})
    assert alias["status"] == "actual"
    assert alias["amount"] == Decimal("0.025")


def test_actual_cost_takes_precedence_over_token_estimate():
    usage = {"prompt_tokens": 100, "completion_tokens": 50, "cost_rub": "1.25"}
    result = polza_request_cost_rub(usage=usage, catalog_row=PRICED_ROW)
    assert result["status"] == "actual"
    assert result["amount"] == Decimal("1.25")
    assert "basis" not in result


def test_verified_price_yields_marked_exact_estimate_never_a_charge():
    usage = {"prompt_tokens": 25, "completion_tokens": 20, "total_tokens": 45}
    result = polza_request_cost_rub(usage=usage, catalog_row=PRICED_ROW)
    assert result["status"] == "estimate"
    # 25 * 7.50 + 20 * 22.50 = 637.5 RUB per million tokens -> 0.0006375 RUB
    assert result["amount"] == Decimal("0.0006375")
    assert result["currency"] == "RUB"
    assert result["charged"] is False
    assert result["cacheCostIncluded"] is False
    assert result["basis"] == {
        "promptTokens": 25,
        "completionTokens": 20,
        "promptPerMillionRub": "7.50",
        "completionPerMillionRub": "22.50",
    }


def test_estimate_from_normalized_catalog_row_end_to_end():
    rows = parse_polza_models({"data": [{
        "id": "openai/gpt-4o",
        "name": "GPT-4o",
        "top_provider": {"context_length": 128000, "pricing": {"prompt_per_million": "7.50", "completion_per_million": "22.50", "currency": "RUB"}},
    }]})
    result = polza_request_cost_rub(usage={"prompt_tokens": 1000, "completion_tokens": 500}, catalog_row=rows[0])
    assert result["status"] == "estimate"
    # 1000 * 7.50 + 500 * 22.50 = 18750 per million -> 0.01875 RUB
    assert result["amount"] == Decimal("0.01875")


def test_unknown_cache_rates_are_never_counted_as_zero():
    row = dict(PRICED_ROW, inputCacheReadPerMillionRub=None, inputCacheWritePerMillionRub=None)
    result = polza_request_cost_rub(usage={"prompt_tokens": 10, "completion_tokens": 5}, catalog_row=row)
    assert result["status"] == "estimate"
    assert result["cacheCostIncluded"] is False
    # No cache cost component appears anywhere: the only cache-aware key is
    # the explicit not-included marker; nothing is counted as a zero price.
    assert "cache" not in str(result["basis"]).lower()
    assert [key for key in result if "cache" in key.lower()] == ["cacheCostIncluded"]
    assert not any("cache" in str(value).lower() and value == 0 for value in result.values())


def test_ambiguous_cost_fails_closed_without_estimate_fallback():
    for usage in [
        {"cost_rub": "NaN", "prompt_tokens": 10, "completion_tokens": 5},
        {"cost_rub": -3, "prompt_tokens": 10, "completion_tokens": 5},
        {"cost_rub": True},
        {"cost_rub": "1.2", "cost": "3.1", "prompt_tokens": 10, "completion_tokens": 5},
    ]:
        result = polza_request_cost_rub(usage=usage, catalog_row=PRICED_ROW)
        assert result["status"] == "unknown", usage
        assert result["reason"] == "actual_invalid", usage
        assert result["amount"] is None


def test_missing_cost_without_price_or_usage_is_unknown_not_zero():
    missing = polza_request_cost_rub(usage={"prompt_tokens": 10, "completion_tokens": 5})
    assert missing["status"] == "unknown"
    assert missing["reason"] == "price_unverified"
    assert missing["amount"] is None

    unverified = polza_request_cost_rub(usage={"prompt_tokens": 10, "completion_tokens": 5}, catalog_row=dict(PRICED_ROW, pricingVerified=False))
    assert unverified["status"] == "unknown"
    assert unverified["reason"] == "price_unverified"

    non_rub = polza_request_cost_rub(usage={"prompt_tokens": 10, "completion_tokens": 5}, catalog_row=dict(PRICED_ROW, currency="USD"))
    assert non_rub["status"] == "unknown"
    assert non_rub["reason"] == "price_unverified"


def test_invalid_token_counts_stay_unknown():
    priced = dict(PRICED_ROW)
    for usage in [
        {"completion_tokens": 5},
        {"prompt_tokens": 10},
        {"prompt_tokens": -1, "completion_tokens": 5},
        {"prompt_tokens": True, "completion_tokens": 5},
        {"prompt_tokens": 10.5, "completion_tokens": 5},
        {"prompt_tokens": "10", "completion_tokens": 5},
    ]:
        result = polza_request_cost_rub(usage=usage, catalog_row=priced)
        assert result["status"] == "unknown", usage
        assert result["reason"] == "usage_tokens_missing", usage


def test_non_dict_usage_is_invalid_and_no_rate_is_ever_invented():
    for usage in [None, [], "cost_rub=1", 7]:
        result = polza_request_cost_rub(usage=usage, catalog_row=PRICED_ROW)
        assert result["status"] == "unknown"
        assert result["reason"] == "usage_invalid"
    result = polza_request_cost_rub(usage={"prompt_tokens": 25, "completion_tokens": 20}, catalog_row=PRICED_ROW)
    keys = set(result) | set(result.get("basis", {}))
    assert not any("rate" in key.lower() or "usd" in key.lower() for key in keys)


@pytest.mark.parametrize("status", ["actual", "estimate", "unknown"])
def test_every_outcome_is_explicit_rub_and_never_a_charge(status):
    usage_by_status = {
        "actual": {"cost_rub": "0.5"},
        "estimate": {"prompt_tokens": 1, "completion_tokens": 1},
        "unknown": {"prompt_tokens": -5, "completion_tokens": 1},
    }
    result = polza_request_cost_rub(usage=usage_by_status[status], catalog_row=PRICED_ROW)
    assert result["status"] == status
    assert result["currency"] == "RUB"
    assert result["charged"] is False