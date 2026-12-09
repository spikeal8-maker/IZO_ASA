"""RUB catalog normalization for the documented Polza /v1/models shape.

Fixtures mirror the official polza-ai/docs examples (gaidy/models.mdx and
api-reference/models/catalog.mdx): prices live in ``top_provider.pricing`` as
RUB-per-million-token strings with ``currency: "RUB"``. The legacy top-level
``pricing`` object from POLZA-TRANSPORT-001 (#284) stays a fallback. The
contract under test: unknown never becomes zero, explicit zero survives,
invalid/negative/non-finite/wrong-type values are rejected, USD is never
renamed to RUB, and conflicting locations fail closed.
"""

from __future__ import annotations

from app.integrations.polza import parse_polza_models

# Verbatim pricing block from the official gaidy/models.mdx response example.
DOCUMENTED_GPT4O = {
    "id": "openai/gpt-4o",
    "name": "GPT-4o",
    "type": "chat",
    "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"], "tokenizer": "o200k_base"},
    "top_provider": {
        "is_moderated": True,
        "context_length": 128000,
        "max_completion_tokens": 16384,
        "pricing": {"prompt_per_million": "7.50", "completion_per_million": "22.50", "currency": "RUB"},
        "endpoints": ["/api/v1/chat/completions"],
    },
}

# Verbatim row shape from the official api-reference/models/catalog.mdx example.
DOCUMENTED_CLAUDE = {
    "id": "anthropic/claude-sonnet-4.6",
    "name": "Anthropic: Claude Sonnet 4.6",
    "type": "chat",
    "created": 1771676872,
    "architecture": {"input_modalities": ["text", "image", "file"], "output_modalities": ["text"]},
    "top_provider": {
        "context_length": 1000000,
        "max_completion_tokens": 128000,
        "pricing": {"prompt_per_million": "366.29460000", "completion_per_million": "1831.47300000", "currency": "RUB"},
    },
}


def _row(model: dict) -> dict:
    rows = parse_polza_models({"data": [model]})
    assert len(rows) == 1
    return rows[0]


def test_documented_top_provider_pricing_is_normalized_to_exact_rub():
    row = _row(DOCUMENTED_GPT4O)
    assert row["pricingVerified"] is True
    assert row["inputPerMillionRub"] == "7.50"
    assert row["outputPerMillionRub"] == "22.50"
    assert row["currency"] == "RUB"
    assert row["priceSource"] == "polza:/api/v1/models"
    # The documented context length lives in top_provider.
    assert row["contextLength"] == 128000


def test_documented_catalog_example_keeps_full_precision_rub_strings():
    row = _row(DOCUMENTED_CLAUDE)
    assert row["inputPerMillionRub"] == "366.29460000"
    assert row["outputPerMillionRub"] == "1831.47300000"
    assert row["contextLength"] == 1000000


def test_legacy_top_level_pricing_still_works_unchanged():
    row = _row({"id": "a/legacy", "pricing": {"currency": "RUB", "prompt_per_million": 17.95, "completion_per_million": "71.79"}})
    assert row["pricingVerified"] is True
    assert row["inputPerMillionRub"] == "17.95"
    assert row["outputPerMillionRub"] == "71.79"


def test_conflicting_locations_fail_closed_instead_of_choosing_one():
    conflicting = {"id": "a/conflict",
                   "pricing": {"currency": "RUB", "prompt_per_million": "1", "completion_per_million": "2"},
                   "top_provider": {"pricing": {"currency": "RUB", "prompt_per_million": "9", "completion_per_million": "9"}}}
    row = _row(conflicting)
    assert row["pricingVerified"] is False
    assert row["inputPerMillionRub"] is None and row["outputPerMillionRub"] is None
    assert row["priceSource"] is None

    agreeing = {"id": "a/agree",
                "pricing": {"currency": "RUB", "prompt_per_million": "5", "completion_per_million": "6"},
                "top_provider": {"pricing": {"currency": "RUB", "prompt_per_million": "5.0", "completion_per_million": "6.0"}}}
    agreed = _row(agreeing)
    assert agreed["pricingVerified"] is True
    # Equal values agree; the documented top_provider block is the source.
    assert agreed["inputPerMillionRub"] == "5.0"


def test_non_rub_documented_prices_are_never_presented_as_rub():
    usd_top = {"id": "a/usd-top", "top_provider": {"pricing": {"currency": "USD", "prompt_per_million": "2", "completion_per_million": "4"}}}
    row = _row(usd_top)
    assert row["pricingVerified"] is False
    assert row["inputPerMillionRub"] is None
    # A USD top_provider block must not be rescued by a legacy RUB block.
    mixed = {"id": "a/mixed",
             "pricing": {"currency": "RUB", "prompt_per_million": "1", "completion_per_million": "2"},
             "top_provider": {"pricing": {"currency": "USD", "prompt_per_million": "1", "completion_per_million": "2"}}}
    assert _row(mixed)["pricingVerified"] is True  # USD block is not a RUB candidate; legacy RUB stands
    assert _row(mixed)["inputPerMillionRub"] == "1"


def test_invalid_documented_prices_reject_without_becoming_zero():
    for bad in ["NaN", "-1", "Infinity", "-0.0001", True, {}, [], "abc", 10**30]:
        row = _row({"id": "a/bad", "top_provider": {"pricing": {"currency": "RUB", "prompt_per_million": bad, "completion_per_million": "5"}}})
        assert row["pricingVerified"] is False, bad
        assert row["inputPerMillionRub"] is None, bad


def test_explicit_zero_price_is_preserved_not_treated_as_unknown():
    row = _row({"id": "a/zero", "top_provider": {"pricing": {"currency": "RUB", "prompt_per_million": 0, "completion_per_million": "0.0"}}})
    assert row["pricingVerified"] is True
    assert row["inputPerMillionRub"] == "0"
    assert row["outputPerMillionRub"] == "0.0"


def test_documented_cache_prices_are_separate_optional_rub_fields():
    row = _row({"id": "a/cache", "top_provider": {"pricing": {
        "currency": "RUB", "prompt_per_million": "7.50", "completion_per_million": "22.50",
        "input_cache_read_per_million": "1.875", "input_cache_write_per_million": "9.375",
    }}})
    assert row["inputCacheReadPerMillionRub"] == "1.875"
    assert row["inputCacheWritePerMillionRub"] == "9.375"

    missing = _row({"id": "a/cache-missing", "top_provider": {"pricing": {"currency": "RUB", "prompt_per_million": "1", "completion_per_million": "2"}}})
    assert missing["inputCacheReadPerMillionRub"] is None
    assert missing["inputCacheWritePerMillionRub"] is None

    zero = _row({"id": "a/cache-zero", "top_provider": {"pricing": {
        "currency": "RUB", "prompt_per_million": "1", "completion_per_million": "2",
        "input_cache_read_per_million": 0, "input_cache_write_per_million": "-1",
    }}})
    assert zero["inputCacheReadPerMillionRub"] == "0"
    assert zero["inputCacheWritePerMillionRub"] is None


def test_unpriced_rows_still_carry_null_cache_fields():
    row = _row({"id": "a/no-price", "top_provider": {"pricing": {"currency": "USD", "prompt_per_million": "1", "completion_per_million": "2", "input_cache_read_per_million": "0.5"}}})
    assert row["pricingVerified"] is False
    assert row["inputCacheReadPerMillionRub"] is None


def test_top_level_context_wins_and_garbage_context_stays_zero():
    row = _row({"id": "a/ctx", "context_length": "64000", "top_provider": {"context_length": 999999}})
    assert row["contextLength"] == 64000
    garbage = _row({"id": "a/ctx-bad", "context_length": "many", "top_provider": {"context_length": 100}})
    assert garbage["contextLength"] == 0


def test_documented_shape_via_mocked_fetch_stays_offline_and_single():
    import asyncio

    import httpx

    seen = []

    def fake(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"data": [DOCUMENTED_CLAUDE]})

    from app.integrations.polza import fetch_polza_models

    rows = asyncio.run(fetch_polza_models(api_key="pza_test_nonproduction_key_123456", transport=httpx.MockTransport(fake)))
    assert len(seen) == 1
    assert seen[0].url.host == "polza.ai" and seen[0].url.path == "/api/v1/models"
    assert rows[0]["inputPerMillionRub"] == "366.29460000"