"""Automatic prices use disposable SQLite settings and mock providers only."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json

import pytest

import main
import test_polza_text_route as fixtures
from app.services import polza_catalog as catalog, polza_retail_admin as retail
from app.services import polza_studio as studio_policy, polza_text_route as chat
from app.services import polza_image_quote as images, polza_image_policy_admin as image_admin
from test_polza_studio import BASE, MODEL, catalog_rows, counts, enable, studio

MODEL_ID = fixtures.POLZA_MODEL_ID
NOW = datetime.now(timezone.utc).isoformat()


@pytest.fixture
def published(tmp_path, monkeypatch):
    monkeypatch.setenv("IZO_POLZA_REFRESH_PUBLISHED_PRICES", "1")
    monkeypatch.setenv("IZO_POLZA_CHAT_CATALOG_ENABLED", "1")
    monkeypatch.delenv("POLZA_CHAT_RELAY_MODELS", raising=False)
    path = tmp_path / "catalog.sqlite"
    fixtures._database(path)
    fixtures._seed_polza_setup(path)
    with closing(fixtures._connect(path)()) as db, db:
        row = dict(fixtures.CATALOG_ROW, catalogChatRoute=True, inputPerMillionRub="9")
        catalog.save_refreshed(db, [row], now=NOW)
        yield db, row


def test_repricing_changes_offer_not_plan_or_stored_limit(published):
    db, row = published
    before = db.total_changes
    entry = chat.polza_entitlement(db, MODEL_ID, "mini")
    assert entry["quote"].retail_in_rub == 15 * 10**8
    assert entry["quote"].retail_out_rub == 375 * 10**7
    assert entry["quote"].reserve_milli_credits <= 10000
    assert not chat.polza_entitlement(db, MODEL_ID, "free")
    assert chat.polza_chat_models(db, "mini")[0]["available"]
    assert retail.read_retail(db)[1][MODEL_ID]["retailInRub"] == "15.00000000"
    assert db.total_changes == before
    catalog.save_refreshed(db, [dict(row, inputPerMillionRub="2000")], now=NOW)
    smaller = chat.polza_entitlement(db, MODEL_ID, "mini")["entry"]
    assert 0 < smaller["max_input_tokens"] < 1000
    assert smaller["max_reserve_milli"] == 10000
    assert not chat.polza_chat_models(db, "mini", system_prompt="Я" * 1000)


@pytest.mark.parametrize("reason", ["conditional", "old", "duplicate", "missing", "overspend", "too_small"])
def test_unconfirmed_rates_never_issue_offers(published, reason):
    db, row = published
    at = NOW
    if reason == "old":
        at = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
    if reason == "conditional":
        row["pricingConditional"] = True
    if reason == "too_small":
        row["inputPerMillionRub"] = "30000"
    if reason == "overspend":
        row["outputPerMillionRub"] = "5000000"
    if reason == "missing":
        row.pop("inputPerMillionRub")
    catalog.save_refreshed(db, [row, row] if reason == "duplicate" else [row], now=at)
    assert chat.polza_chat_models(db, "mini") == []
    assert chat.polza_entitlement(db, MODEL_ID, "mini") is None


def test_studio_chat_follows_exact_id_once_and_direct_disable_wins(published):
    db, row = published
    model = row["upstreamId"]
    old = dict(kind="chat", model=model, profile={"limit": 256}, tokens=2, credit="5")
    policy = {model: dict(quote=old, enabled=True, plans=["mini"])}
    db.execute("DELETE FROM admin_settings WHERE key=?", (retail.RETAIL_SETTINGS_KEY,))
    db.execute("INSERT INTO admin_settings VALUES (?,?,?)", (studio_policy.KEY, json.dumps(policy), NOW))
    assert chat.polza_entitlement(db, MODEL_ID, "mini")["entry"]["max_input_tokens"] == 2048
    assert not chat.polza_entitlement(db, MODEL_ID, "free")
    assert model not in studio_policy.admin_rows(db, lambda: {"tokenRub": 5})
    rev, rows = retail.read_retail(db)
    retail.write_retail(db, revision=rev, model_id=MODEL_ID, entry=dict(rows[MODEL_ID], enabled=False),
                        actor={}, request=None, record_audit_fn=lambda *a, **k: None)
    assert not chat.polza_entitlement(db, MODEL_ID, "mini")


def test_studio_reprices_but_rejects_the_previous_offer_and_other_plan(studio, monkeypatch):
    monkeypatch.setenv("IZO_POLZA_REFRESH_PUBLISHED_PRICES", "1")
    client, who, fake = studio
    with client() as c:
        previous = enable(c)
        with closing(main.db()) as db, db:
            catalog.save_refreshed(db, catalog_rows("9"), now=NOW)
        offer, = c.get(BASE + "/offers").json()["items"]
        assert offer["model"] == MODEL and offer["retail"] == "15.00" and offer["tokens"] == 8
        assert c.post(BASE + "/generate", json=previous).status_code == 409
        who.update(internal_user_id="B", legacy_user_id="B")
        c.headers["X-IZO-Studio-Owner"] = "B"
        assert not c.get(BASE + "/offers").json()["items"]
    assert fake.sends == 0 and counts() == (0, 0, 100)


def test_image_retail_respects_existing_supplier_limit(published):
    db, _ = published
    rule = dict(enabled=True, plans=["mini"], retailRub="5", creditRub="2", supplierCapRub="4")
    db.execute("INSERT INTO admin_settings VALUES (?,?,?)", (images.SETTINGS_KEY, json.dumps(rule), NOW))
    unit = dict(unit="per_request", amount="3.60")
    row = dict(id=images.MODEL_ID, provider="polza", upstreamId=images.MODEL_ID[6:], modelType="image",
               pricingConditional=False, currency="RUB", quotedUnits=[unit])
    catalog.save_refreshed(db, [row], now=NOW)
    assert images.quote_image(db, plan="mini").tokens == 3
    assert image_admin.read_policy(db)["policy"]["retailRub"] == "6"
    unit["amount"] = "1"
    catalog.save_refreshed(db, [row], now=NOW)
    assert images.quote_image(db, plan="mini").tokens == 1
    current = image_admin.read_policy(db)
    assert current["policy"]["retailRub"] == "1.67"
    image_admin.save_policy(db, {"policy": current["policy"], "revision": current["revision"]},
                            now_iso=NOW, audit=lambda _: None)
    unit["amount"] = "4.01"
    catalog.save_refreshed(db, [row], now=NOW)
    with pytest.raises(ValueError, match="ABOVE_CONFIGURED_PRICE"):
        images.quote_image(db, plan="mini")


def test_catalog_import_discards_conflicting_duplicate_ids(monkeypatch):
    import asyncio
    import httpx

    monkeypatch.setenv("IZO_POLZA_REFRESH_PUBLISHED_PRICES", "1")
    rows = [{"id": name, "name": name, "pricing": {"currency": "RUB", "prompt_per_million": price}}
            for name, price in (("x/alpha", 1), ("x/alpha", 2), ("x/beta", 2))]

    def reply(_request):
        return httpx.Response(200, json={"data": rows})

    result = asyncio.run(catalog.fetch_private_catalog(transport=httpx.MockTransport(reply)))
    assert [r["upstreamId"] for r in result] == ["x/beta"]


def test_new_input_requirements_need_new_approval(studio, monkeypatch):
    monkeypatch.setenv("IZO_POLZA_REFRESH_PUBLISHED_PRICES", "1")
    client, _, fake = studio
    with client() as c:
        enable(c)
        rows = catalog_rows()
        rows[0]["studioInput"]["limit"] = 512
        with closing(main.db()) as db, db:
            catalog.save_refreshed(db, rows, now=NOW)
        assert not c.get(BASE + "/offers").json()["items"]
    assert fake.sends == 0
