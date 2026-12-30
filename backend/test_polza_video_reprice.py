"""Video prices, direct admission caps and the two frame-capable Wan upgrades."""
from contextlib import closing
from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
import sqlite3

import pytest

import main
from app.services import polza_studio as policy, polza_video_sale as sale
from app.services import polza_video_offer as direct
from test_polza_profiles import publish, source
from test_polza_studio import BASE, NOW, catalog, counts, studio, wire
from test_polza_video_offer import MODEL


@pytest.fixture
def prices(monkeypatch):
    for key in ("IZO_POLZA_REFRESH_PUBLISHED_PRICES", "IZO_POLZA_STUDIO_VIDEO_ENABLED",
                "IZO_POLZA_VIDEO_SALES_ENABLED", "IZO_POLZA_STUDIO_I2V_ENABLED", "IZO_POLZA_STUDIO_ENABLED"):
        monkeypatch.setenv(key, "1")
    monkeypatch.setenv("IZO_POLZA_STUDIO_UNIX_SOCKET", wire.SOCKET)


def wan(model, route, price, duration):
    record = source("video")
    record["id"] = model
    p = record["top_provider"]
    p["name"] = route
    p["parameters"].update(duration={"default": duration}, aspect_ratio={"default": "16:9"},
                           resolution={"default": "480p"})
    p["pricing"] = {"currency": "RUB", "unitParam": "duration", "tiers": [
        {"conditions": [], "cost_rub": "24.88782"}, {"conditions": ["resolution=480p"], "cost_rub": price}]}
    return record


def refresh(record):
    mid = record["id"]
    row = dict(id="polza:" + mid, upstreamId=mid, modelType="video", name=mid)
    with closing(main.db()) as db, db:
        catalog.save_refreshed(db, policy.enrich({"data": [record]}, [row]), now=NOW)


@pytest.mark.parametrize("model,origin,rate,retail,tokens", [
    ("alibaba/wan-3.0", "Alibaba", "6.221955", "20.74", 11),
    ("alibaba/wan-3.0-prime", "openrouter", "8.4618588", "28.21", 15),
])
def test_repriced_wan(studio, prices, monkeypatch, model, origin, rate, retail, tokens):
    client, who, fake = studio
    with client() as c:
        old, = publish(c, wan(model, origin, "20", "2"))
        refresh(wan(model, "falai", rate, 2))
        offer, = c.get(BASE + "/offers").json()["items"]
        assert offer["retail"] == retail and offer["tokens"] == tokens and offer["frameAllowed"]
        assert offer["defaults"]["duration"] == 2 and offer["quote"] != old["quote"]
        result = c.post(BASE + "/generate", json=dict(model=model, prompt="Sky", quote=old["quote"]))
        assert result.status_code == 409
        with monkeypatch.context() as patch:
            patch.setenv("IZO_POLZA_STUDIO_I2V_ENABLED", "0")
            assert not c.get(BASE + "/offers").json()["items"][0]["frameAllowed"]
            patch.setenv("IZO_POLZA_VIDEO_SALES_ENABLED", "0")
            assert not c.get(BASE + "/offers").json()["items"]
        who.update(internal_user_id="B", legacy_user_id="B")
        c.headers["X-IZO-Studio-Owner"] = "B"
        assert not c.get(BASE + "/offers").json()["items"]
    assert fake.sends == 0 and counts() == (0, 0, 100)


@pytest.mark.parametrize("variant", [
    "other-model", "other-route", "duration", "mixed", "override", "duplicate", "off",
    "missing-unit", "no-resolution", "wrong-origin", "zero", "invalid",
])
def test_no_implicit_video_changes(studio, prices, monkeypatch, variant):
    client, _, fake = studio
    mid = "fixture/wan" if variant == "other-model" else "alibaba/wan-3.0"
    with client() as c:
        publish(c, wan(mid, "openrouter" if variant == "wrong-origin" else "Alibaba", "12", "2"))
        current = wan(mid, "falai", "6", 2)
        top = current["top_provider"]
        if variant == "other-route":
            top["name"] = "another"
        if variant == "duration":
            top["parameters"]["duration"]["default"] = 4
        if variant == "mixed":
            top["pricing"]["per_request"] = "1"
        if variant == "override":
            top["pricing"]["overrides"] = [{"per_request": "25"}]
        if variant == "duplicate":
            top["pricing"]["tiers"].append(deepcopy(top["pricing"]["tiers"][-1]))
        if variant == "missing-unit":
            del top["pricing"]["unitParam"]
        if variant == "no-resolution":
            top["pricing"]["tiers"].pop()
        if variant in ("zero", "invalid"):
            top["pricing"]["tiers"].append(dict(conditions=["resolution=720p"],
                                                   cost_rub="0" if variant == "zero" else "bad"))
        if variant == "off":
            monkeypatch.setenv("IZO_POLZA_REFRESH_PUBLISHED_PRICES", "0")
        refresh(current)
        assert not c.get(BASE + "/offers").json()["items"]
    assert fake.sends == 0 and counts() == (0, 0, 100)


def test_native_retail_cap_and_revocation(prices):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE admin_settings(key TEXT PRIMARY KEY, value_json TEXT, updated_at TEXT)")
        rule = dict(enabled=True, plans=["mini"], retailRub="4", creditRub="2", supplierCapRub="3.04")
        db.execute("INSERT INTO admin_settings VALUES (?,?,?)", (sale.POLICY_KEY, json.dumps(rule), NOW))
        row = dict(id=sale.MODEL, modelType="video")
        def observe(record):
            catalog.save_refreshed(db, sale.enrich_catalog({"data": [record]}, [dict(row)]), now=NOW)
        observe(MODEL)
        assert sale.read_policy(db)[1]["retailRub"] == "5.07"
        current = sale.local_sale(db, "mini", runtime_allow=True)
        assert current.retail_rub == Decimal("5.07") and current.credits == 3
        assert sale.local_sale(db, "free", runtime_allow=True) is None
        raised = deepcopy(MODEL)
        raised["top_provider"]["pricing"]["tiers"][0]["cost_rub"] = "3.10"
        observe(raised)
        assert sale.local_sale(db, "mini", runtime_allow=True) is None
        reduced = deepcopy(MODEL)
        for tier in reduced["top_provider"]["pricing"]["tiers"]:
            tier["cost_rub"] = "1.50"
        observe(reduced)
        assert sale.local_sale(db, "mini", runtime_allow=True).retail_rub == Decimal("2.50")
        db.execute("INSERT INTO admin_settings VALUES (?,?,?)", (policy.MARGIN, "0", NOW))
        assert sale.local_sale(db, "mini", runtime_allow=True).retail_rub == Decimal("1.50")
        for field in ("provider", "model"):
            blocked = deepcopy(MODEL)
            (blocked["top_provider"] if field == "provider" else blocked)["disabled"] = True
            observe(blocked)
            assert sale.local_sale(db, "mini", runtime_allow=True) is None


def test_relay_requires_positive_bounded_rub(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "ops/docker/dev"))
    import polza_video_relay as relay
    body = direct.wire_body("sky")
    for cap in (1.62, 3.5, 0.00000001):
        body["provider"]["max_price"]["request"] = cap
        relay.validate_body(json.dumps(body).encode())
    for cap in (-1.0, 0.0, 3.51, 0.000000001, True, "1.62", None):
        body["provider"]["max_price"]["request"] = cap
        with pytest.raises(ValueError):
            relay.validate_body(json.dumps(body).encode())
