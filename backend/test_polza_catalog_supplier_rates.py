import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import httpx
import pytest

from app.integrations.polza import parse_polza_models
from app.services.polza_catalog import catalog_state, fetch_private_catalog, save_refreshed
from app.services.polza_catalog_autorefresh import refresh_if_due
from app.services.polza_catalog_supplier_rates import with_catalog_supplier_rates


def model(id, type, **pricing):
    return {"id": id, "type": type, "top_provider": {"pricing": {"currency": "RUB", **pricing}}}


@pytest.mark.parametrize(("raw", "expected"), [
    (model("x/video", "video", unitParam="duration", billingUnit="input_output_duration", tiers=[
        {"cost_rub":"13.87500000","conditions":["resolution=480p","has_video=false"]},
        {"cost_rub":"8.62500000","conditions":["resolution=480p","has_video=true"]},
    ]), [("tier_input_output_duration", "13.87500000"), ("tier_input_output_duration", "8.62500000")]),
    (model("x/photo", "image", tiers=[{"cost_rub":"3.00","conditions":["image_resolution=1K"]}]),
     [("tier_parameter", "3.00")]),
    (model("x/3d", "3d", tiers=[{"cost_rub":"60.58270000","conditions":["texture=HD","quad=true"]}]),
     [("tier_parameter", "60.58270000")]),
    (model("x/emb", "embedding", prompt_per_million="14.74600000"), [("prompt_per_million","14.74600000")]),
    (model("x/decision", "classification", prompt_per_million="12.11654000"), [("prompt_per_million","12.11654000")]),
    (model("x/tokens", "image", image_output_per_million="3634962.00000000"),
     [("image_output_per_million","3634962.00000000")]),
])
def test_observed_formats_preserve_exact_rub_and_do_not_change_sale_data(raw, expected):
    payload = {"data": [raw]}
    rows = parse_polza_models(payload)
    before = deepcopy(rows)
    with_catalog_supplier_rates(payload, rows)
    assert rows[0].pop("catalogObservationVersion") == 3
    rates = rows[0].pop("catalogSupplierRates")
    assert [(item["unit"], item["amount"]) for item in rates] == expected
    assert rows == before


def test_wrong_currency_malformed_conditions_negative_and_float_precision_do_not_create_rates():
    bad = model("x/one", "image", tiers=[
        {"cost_rub":"3.2","conditions":["not a rule"]},
        {"cost_rub":"3.123456789","conditions":[]},
        {"cost_rub":"-1","conditions":[]},
        {"cost_rub":"5.00","conditions":None},
    ])
    usd = model("x/two", "image", currency="USD", image_output_per_million="7")
    bad_currency = model("x/three", "image", currency={"invalid":True}, image_output_per_million="7")
    payload = {"data": [bad, usd, bad_currency]}
    assert all("catalogSupplierRates" not in row for row in
               with_catalog_supplier_rates(payload, parse_polza_models(payload)))


def test_auto_refresh_replaces_visible_rates_without_writing_prices_or_ledger(tmp_path):
    path = tmp_path / "catalog.sqlite"
    now = datetime(2026,12,14,tzinfo=timezone.utc)
    def connect():
        return sqlite3.connect(path)
    def payload(rate):
        return {"data":[model("x/photo", "image", tiers=[
            {"cost_rub":rate,"conditions":["image_resolution=1K"]}])]}
    with connect() as conn:
        conn.execute("CREATE TABLE admin_settings(key TEXT PRIMARY KEY,value_json TEXT,updated_at TEXT)")
        conn.execute("CREATE TABLE token_ledger(id TEXT)")
        conn.execute("INSERT INTO admin_settings VALUES ('polza_text_retail_v1','{}','fixture')")
        first = payload("3.00")
        save_refreshed(conn, with_catalog_supplier_rates(first, parse_polza_models(first)),
                       now=(now-timedelta(hours=5)).isoformat())
    def reply(request):
        assert request.method == "GET" and request.url.path == "/api/v1/models"
        assert "Authorization" not in request.headers
        return httpx.Response(200, json=payload("4.50"))
    async def fetch():
        return await fetch_private_catalog(transport=httpx.MockTransport(reply))
    assert asyncio.run(refresh_if_due(connect, fetch, clock=lambda:now)) == "refreshed"
    with connect() as conn:
        result = catalog_state(conn)
        assert result["revision"] == 2
        assert result["rows"][0]["catalogSupplierRates"] == [
            {"unit":"tier_parameter","amount":"4.50","conditions":["image_resolution=1K"]}]
        assert result["rows"][0]["quotedUnits"] is None
        assert conn.execute("SELECT count(*) FROM token_ledger").fetchone() == (0,)
        assert json.loads(conn.execute("SELECT value_json FROM admin_settings WHERE key=?",
                                      ("polza_text_retail_v1",)).fetchone()[0]) == {}


@pytest.mark.parametrize(("primary", "fallback", "expected"), [
    ({}, {"prompt_per_million":"14.746"}, [("prompt_per_million", "14.746")]),
    ({"prompt_per_million":"3"}, {"prompt_per_million":"4"}, []),
    ({"prompt_per_million":"3"}, {"prompt_per_million":"3.00"}, [("prompt_per_million", "3")]),
    ({"prompt_per_million":"bad"}, {"prompt_per_million":"4"}, []),
    ({}, {"tiers":[{"cost_rub":"7","conditions":[]}]}, [("tier_parameter","7")]),
    ({"tiers":[{"cost_rub":"3","conditions":[]}]},
     {"tiers":[{"cost_rub":"7","conditions":[]}]}, []),
])
def test_supplier_disagreement_is_not_displayed_but_missing_fields_can_fall_back(primary, fallback, expected):
    item = model("x/fallback", "image", **primary)
    item["pricing"] = {"currency":"RUB", **fallback}
    payload = {"data": [item]}
    row, = with_catalog_supplier_rates(payload, parse_polza_models(payload))
    assert [(rate["unit"], rate["amount"]) for rate in row.get("catalogSupplierRates", [])] == expected


def test_reference_resolution_model_does_not_change_quote_or_reuse_different_route():
    tiers = [{"conditions": [], "cost_rub": "13.50"}]
    expected = dict(zip(("1K", "2K", "4K", "8K"), ("3.00", "4.50", "6.75", "13.50"), strict=True))
    tiers.extend({"conditions": [f"image_resolution={key}"], "cost_rub": amount}
                 for key, amount in expected.items())
    raw = model("google/gemini-nano-banana-3", "image", tiers=tiers)
    raw["top_provider"]["name"] = "mie"
    raw["endpoints"] = ["/api/v1/media", "/api/v1/images/generations"]
    raw["parameters"] = {"image_resolution": {"values": list(expected)}}

    def normalize(item):
        payload = {"data": [item]}
        row, = with_catalog_supplier_rates(payload, parse_polza_models(payload))
        assert not row["quotedUnits"]
        return row

    preview = normalize(raw)["catalogResolutionExample"]
    assert preview == {"route": "mie", "mode": "text_to_image", "refs": 0,
                       "rates": [{"resolution": key, "amount": amount} for key, amount in expected.items()]}
    changed = deepcopy(raw)
    changed["top_provider"]["pricing"]["tiers"][2]["cost_rub"] = "5.25"
    assert normalize(changed)["catalogResolutionExample"]["rates"][1]["amount"] == "5.25"
    for alteration in ("route", "duplicate", "missing", "unknown", "zero", "currency"):
        other = deepcopy(raw)
        top = other["top_provider"]
        if alteration == "route":
            top["name"] = "different"
        elif alteration == "duplicate":
            top["pricing"]["tiers"][2]["conditions"] = ["image_resolution=1K"]
        elif alteration == "missing":
            top["pricing"]["tiers"].pop()
        elif alteration == "unknown":
            top["pricing"]["tiers"][2]["conditions"].append("has_image=true")
        elif alteration == "zero":
            top["pricing"]["tiers"][2]["cost_rub"] = "0"
        else:
            top["pricing"]["currency"] = "USD"
        assert "catalogResolutionExample" not in normalize(other)


def test_grok_duration_example_is_reference_only_and_does_not_reuse_ambiguous_units():
    tiers = [{"conditions": [], "cost_rub": "3.0375"},
             {"conditions": ["resolution=480p"], "cost_rub": "1.62"},
             {"conditions": ["resolution=720p"], "cost_rub": "3.0375"}]
    raw = model("grok-imagine-video-1-5", "video", unitParam="duration", tiers=tiers)
    raw["top_provider"]["name"] = "mie"
    raw["endpoints"] = ["/api/v1/media", "/api/v1/media/:id/operations"]
    raw["parameters"] = {"prompt": {}, "aspect_ratio": {}, "images": {},
                         "duration": {"min": 1, "max": 15}, "resolution": {"values": ["480p", "720p"]}}

    def normalize(item):
        payload = {"data": [item]}
        row, = with_catalog_supplier_rates(payload, parse_polza_models(payload))
        assert not row["quotedUnits"]
        return row

    preview = normalize(raw)["catalogVideoDurationExample"]
    assert preview == {"route": "mie", "mode": "text_to_video", "refs": 0,
                       "minSeconds": 1, "maxSeconds": 15, "rates": [
                           {"resolution": "480p", "rubPerSecond": "1.62"},
                           {"resolution": "720p", "rubPerSecond": "3.0375"}]}
    for field in ("duplicate", "alternative_unit", "no_cap", "route", "audio"):
        other = deepcopy(raw)
        top = other["top_provider"]
        if field == "duplicate":
            top["pricing"]["tiers"][2]["conditions"] = ["resolution=480p"]
        elif field == "alternative_unit":
            top["pricing"]["billingUnit"] = "input_output_duration"
        elif field == "no_cap":
            other["parameters"]["duration"]["max"] = 121
        elif field == "audio":
            other["parameters"]["audio"] = {}
        else:
            top["name"] = "unknown"
        assert "catalogVideoDurationExample" not in normalize(other)
