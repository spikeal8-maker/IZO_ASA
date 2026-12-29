"""Catalog display changes must preserve only previously approved terms."""
from contextlib import closing

import pytest

import main
from app.services import polza_catalog as catalog
from test_polza_studio import ADMIN, BASE, MODEL, NOW, catalog_rows, counts, enable, studio


def refresh(label, price="6.01", limit=1024):
    rows = catalog_rows(price)
    rows[0]["name"] = label
    rows[0]["studioInput"]["limit"] = limit
    with closing(main.db()) as conn, conn:
        catalog.save_refreshed(conn, rows, now=NOW)


def test_renamed_model_keeps_publication_and_plan_boundary(studio):
    client, who, fake = studio
    with client() as c:
        prior = enable(c)
        refresh("Tripo renamed")
        entry = c.get(ADMIN).json()["models"][MODEL]
        assert entry["enabled"] and entry["current"] and entry["plans"] == ["plus"]
        offer, = c.get(BASE + "/offers").json()["items"]
        assert (offer["model"], offer["name"]) == (MODEL, "Tripo renamed")
        assert (offer["retail"], offer["tokens"]) == ("10.02", 6)
        assert c.post(BASE + "/generate", json=prior).status_code == 409
        who.update(internal_user_id="B", legacy_user_id="B")
        c.headers["X-IZO-Studio-Owner"] = "B"
        assert c.get(BASE + "/offers").json()["items"] == []
    assert fake.sends == 0 and counts() == (0, 0, 100)


@pytest.mark.parametrize("price,limit", [("6.02", 1024), ("6.01", 512)])
def test_rename_cannot_mask_changed_cost_or_profile(studio, price, limit):
    client, _, fake = studio
    with client() as c:
        prior = enable(c)
        refresh("Tripo renamed", price, limit)
        assert not c.get(ADMIN).json()["models"][MODEL]["current"]
        assert c.get(BASE + "/offers").json()["items"] == []
        assert c.post(BASE + "/generate", json=prior).status_code == 403
    assert fake.sends == 0 and counts() == (0, 0, 100)
