from __future__ import annotations

from decimal import Decimal

import pytest

from app.integrations.polza import (
    PolzaTransportError,
    extract_polza_actual_cost_rub,
    parse_polza_models,
    polza_public_model_id,
)


MODEL = "openai/gpt-4o"


def test_polza_catalog_namespaces_ids_and_preserves_rub_prices():
    rows = parse_polza_models({"data": [{
        "id": MODEL,
        "name": "OpenAI GPT-4o",
        "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
        "context_length": "128000",
        "pricing": {"currency": "RUB", "prompt_per_million": "17.95", "completion_per_million": "71.79"},
    }]})
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == "polza:" + MODEL and row["provider"] == "polza"
    assert row["inputModalities"] == ["image", "text"]
    assert row["outputModalities"] == ["text"]
    assert row["inputPerMillionRub"] == "17.95"
    assert row["outputPerMillionRub"] == "71.79"
    assert row["currency"] == "RUB" and row["pricingVerified"]
    assert row["priceSource"] == "polza:/api/v1/models"
    assert polza_public_model_id(MODEL) != MODEL
    assert polza_public_model_id(rows[0]["id"]) == rows[0]["id"]


def test_catalog_never_invents_prices_or_flattens_unverified_routes():
    rows = parse_polza_models({"models": [
        {"id": "a/no-currency", "pricing": {"prompt_per_million": 2, "completion_per_million": 4}},
        {"id": "a/usd", "pricing": {"currency": "USD", "prompt_per_million": 2, "completion_per_million": 4}},
        {"id": "a/route-only", "routes": [{"pricing": {"currency": "RUB", "prompt_per_million": 1, "completion_per_million": 2}}]},
        {"id": "a/bad", "pricing": {"currency": "RUB", "prompt_per_million": "NaN", "completion_per_million": -1}},
        {"id": "a/zero", "pricing": {"currency": "RUB", "prompt_per_million": 0, "completion_per_million": 0}},
        {"id": "a/zero", "pricing": {"currency": "RUB", "prompt_per_million": 10, "completion_per_million": 10}},
        {"name": "no id"}, {"id": "evil:wrong/model"}, 1,
    ]})
    assert len(rows) == 5
    by_id = {row["upstreamId"]: row for row in rows}
    for name in ["a/no-currency", "a/usd", "a/route-only", "a/bad"]:
        assert by_id[name]["pricingVerified"] is False
        assert by_id[name]["inputPerMillionRub"] is None
        assert by_id[name]["priceSource"] is None
    assert by_id["a/zero"]["pricingVerified"] is True
    assert by_id["a/zero"]["inputPerMillionRub"] == "0"


@pytest.mark.parametrize("payload", [None, {}, {"data": None}, {"data": {}}, []])
def test_catalog_rejects_bad_schema(payload):
    with pytest.raises(PolzaTransportError, match="POLZA_CATALOG_INVALID"):
        parse_polza_models(payload)


def test_actual_cost_is_rub_not_usd_and_never_zero_on_missing():
    assert extract_polza_actual_cost_rub({"usage": {"cost_rub": 1.25, "cost": 1.25}}) == Decimal("1.25")
    assert extract_polza_actual_cost_rub({"usage": {"cost": "0.025"}}) == Decimal("0.025")
    assert extract_polza_actual_cost_rub({"usage": {"cost_rub": 0}}) == Decimal("0")
    assert extract_polza_actual_cost_rub({"usage": {"prompt_tokens": 10}}) is None
    assert extract_polza_actual_cost_rub({"choices": []}) is None


@pytest.mark.parametrize("usage,code", [
    ({"cost_rub": "NaN"}, "POLZA_COST_INVALID"),
    ({"cost_rub": "-3"}, "POLZA_COST_INVALID"),
    ({"cost_rub": True}, "POLZA_COST_INVALID"),
    ({"cost_rub": 1.2, "cost": 3.1}, "POLZA_COST_CONFLICT"),
    ({"cost_rub": "1E99999"}, "POLZA_COST_INVALID"),
])
def test_cost_rejects_invalid_and_conflicting_values(usage, code):
    with pytest.raises(PolzaTransportError, match=code):
        extract_polza_actual_cost_rub({"usage": usage})
