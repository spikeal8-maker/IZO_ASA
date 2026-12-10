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


# --- IZO-POLZA-CATALOG-BUSINESS-TABLE-001: business metadata -------------------
#
# The verified production /api/v1/models payload (386 rows) carries owned_by,
# type, created and architecture modality arrays on every row; top_provider.
# pricing uses prompt/completion_per_million only where the model is
# token-priced, and distinct units (per_request, stt_per_minute, ...) elsewhere.
# These pin additive metadata parsing: honest labels, authoritative grouping,
# exact not-comparable units.


def test_owned_by_is_the_manufacturer_label_and_garbage_stays_null():
    assert _row({"id": "openai/gpt-4o", "owned_by": "OpenAI"})["ownedBy"] == "OpenAI"
    assert _row({"id": "a/s1", "owned_by": "  DeepSeek  "})["ownedBy"] == "DeepSeek"
    for bad in [None, "", "   ", 42, True, ["OpenAI"], "x" * 65]:
        assert _row({"id": "a/s2", "owned_by": bad})["ownedBy"] is None, bad
    assert _row({"id": "a/s3"})["ownedBy"] is None  # missing -> labeled supplier fallback


def test_created_is_a_provider_catalog_date_not_a_release_date():
    assert _row({"id": "a/d1", "created": 1771748872})["catalogDate"] == "2026-02-22"
    for bad in [None, "1771748872", True, -5, 0, 4102444801, 1.5, float("nan")]:
        assert _row({"id": "a/d2", "created": bad})["catalogDate"] is None, bad


def test_group_uses_the_authoritative_type_not_input_modalities():
    # A chat model that accepts image input is still a text model.
    chat = _row({"id": "a/g1", "type": "chat",
                 "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]}})
    assert chat["group"] == "text" and chat["modelType"] == "chat"
    for model_type, group in {"image": "image", "video": "video", "audio": "audio", "tts": "audio",
                              "stt": "audio", "embedding": "embeddings", "classification": "classification", "music": "music", "3d": "3d"}.items():
        assert _row({"id": "a/g2", "type": model_type})["group"] == group, model_type
    unknown = _row({"id": "a/g3", "type": "rerank"})
    assert unknown["group"] == "other" and unknown["modelType"] == "rerank"
    assert _row({"id": "a/g4", "type": 7})["modelType"] is None


def test_missing_type_falls_back_to_output_modalities_only():
    # No type: output modalities decide; input image alone never means image gen.
    for outputs, group in [(["embeddings"], "embeddings"), (["image"], "image"),
                           (["audio"], "audio"), (["text"], "text")]:
        assert _row({"id": "a/m1", "architecture": {"output_modalities": outputs}})["group"] == group
    assert _row({"id": "a/m2", "architecture": {"input_modalities": ["image"]}})["group"] == "other"
    assert _row({"id": "a/m3"})["group"] == "other"


def test_distinct_units_are_kept_exact_and_never_converted_to_token_prices():
    assert _row(DOCUMENTED_GPT4O)["quotedUnits"] is None  # token pair only
    stt = _row({"id": "ai-sage/gigaam-v3", "type": "stt",
                "top_provider": {"pricing": {"currency": "RUB", "stt_per_minute": "12.50"}}})
    assert stt["pricingVerified"] is False
    assert stt["inputPerMillionRub"] is None and stt["outputPerMillionRub"] is None
    assert stt["quotedUnits"] == [{"unit": "stt_per_minute", "amount": "12.50"}]
    tts = _row({"id": "elevenlabs/multilingual-v2", "type": "tts",
                "top_provider": {"pricing": {"currency": "RUB",
                                             "tts_per_million_characters": "800", "per_request": "0.5"}}})
    assert {"unit": "tts_per_million_characters", "amount": "800"} in tts["quotedUnits"]
    assert {"unit": "per_request", "amount": "0.5"} in tts["quotedUnits"]
    # Invalid unit amounts are dropped, not zeroed.
    assert _row({"id": "a/u1", "top_provider": {"pricing": {"currency": "RUB", "per_request": "-1"}}})["quotedUnits"] is None


def test_unknown_unit_fields_are_not_quoted_and_block_selection_fails_closed():
    # Unknown numeric fields are not quoted.
    row = _row({"id": "a/u2", "top_provider": {"pricing": {"currency": "RUB",
                                                           "per_request": "3", "future_unit_xyz": "9"}}})
    assert {entry["unit"]: entry["amount"] for entry in row["quotedUnits"]} == {"per_request": "3"}
    assert row["pricingVerified"] is False
    # A USD-only block never quotes RUB units.
    assert _row({"id": "a/u3", "top_provider": {"pricing": {"currency": "USD", "per_request": "2"}}})["quotedUnits"] is None
    # A single RUB block quotes its units even without a token pair.
    assert _row({"id": "a/u4", "top_provider": {"pricing": {"currency": "RUB", "per_request": "1"}}})["quotedUnits"] == [{"unit": "per_request", "amount": "1"}]
    # Two RUB blocks with different units and no agreed pair stay unknown.
    ambiguous = _row({"id": "a/u5", "pricing": {"currency": "RUB", "per_request": "1"},
                      "top_provider": {"pricing": {"currency": "RUB", "per_request": "2"}}})
    assert ambiguous["quotedUnits"] is None
    # Each unit must agree independently, including when token prices match.
    agreed = _row({"id": "a/u6",
                   "pricing": {"currency": "RUB", "prompt_per_million": "5", "completion_per_million": "6", "per_request": "9"},
                   "top_provider": {"pricing": {"currency": "RUB", "prompt_per_million": "5.0", "completion_per_million": "6.0", "per_request": "9"}}})
    assert agreed["pricingVerified"] is True
    assert agreed["quotedUnits"] == [{"unit": "per_request", "amount": "9"}]

def test_catalog_flags_conditional_pricing_instead_of_claiming_one_universal_rate():
    model = {"id": "a/conditional", "top_provider": {"pricing": {
        "currency": "RUB", "per_request": "4", "tiers": [{"condition": "4k"}], "unrelated_count": 9}}}
    row = _row(model)
    assert row["pricingConditional"] is True
    assert row["quotedUnits"] == [{"unit": "per_request", "amount": "4"}]
    assert _row(DOCUMENTED_GPT4O)["pricingConditional"] is False


def test_matching_token_rates_do_not_authorize_conflicting_native_price():
    token = {"currency": "RUB", "prompt_per_million": "5", "completion_per_million": "6"}
    row = _row({"id": "a/conflict", "pricing": {**token, "per_request": "1", "stt_per_minute": "2"},
                "top_provider": {"pricing": {**token, "per_request": "9", "stt_per_minute": "2"}}})
    assert row["pricingVerified"] is True
    assert row["quotedUnits"] == [{"unit": "stt_per_minute", "amount": "2"}]
