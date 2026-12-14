"""Isolated admin catalogue estimate route tests."""
from datetime import datetime, timezone

from backend.test_polza_admin import FAKE, KEY_NAME, admin_app


QA_URL = "/api/admin/polza/qa-image-estimate"
QA_RATES = {"1K": "3.00", "2K": "4.50", "4K": "6.75", "8K": "13.50"}


def qa_catalog(admin_app):
    """Persist one real normalized Nano Banana 3 snapshot through the service."""
    from backend.app.integrations.polza import parse_polza_models
    from backend.app.services.polza_catalog import save_refreshed
    from backend.app.services.polza_catalog_supplier_rates import with_catalog_supplier_rates

    tiers = ([{"conditions": [], "cost_rub": "13.50"}]
             + [{"conditions": [f"image_resolution={key}"], "cost_rub": value} for key, value in QA_RATES.items()])
    payload = {"data": [{"id": "google/gemini-nano-banana-3", "type": "image",
                         "top_provider": {"name": "mie", "pricing": {"currency": "RUB", "tiers": tiers}},
                         "endpoints": ["/api/v1/media", "/api/v1/images/generations"],
                         "parameters": {"image_resolution": {"values": list(QA_RATES)}}}]}
    rows = with_catalog_supplier_rates(payload, parse_polza_models(payload))
    _, _, _, _, db = admin_app
    with db() as conn:
        return save_refreshed(conn, rows, now=datetime.now(timezone.utc).isoformat())


def qa_get(client, query):
    return client.get(QA_URL + query)


def test_qa_estimate_requires_admin_is_read_only_and_never_probes(admin_app):
    """Admin-only, no-store, pure SELECT, and no audit row or supplier probe."""
    client, _, audit, called, db = admin_app
    from backend.app.services.polza_catalog import CATALOG_SETTINGS_KEY

    qa_catalog(admin_app)
    c, query = client(), "?revision=1&resolution=4K&budgetRub=8.00"
    # httpx merges client defaults, so an empty header exercises real denial.
    for auth in ("", "wrong"):
        assert qa_get(c, query).status_code == 200
        assert c.get(QA_URL + query, headers={"Authorization": auth}).status_code == 403
    response = qa_get(c, query)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json() == {"canEstimate": True, "estimatedCostRub": "6.75", "canDispatch": False,
                               "blocker": "POLZA_QA_VENDOR_HARD_CAP_UNVERIFIED", "catalogRevision": 1}
    with db() as conn:
        assert [row[0] for row in conn.execute("SELECT key FROM admin_settings")] == [CATALOG_SETTINGS_KEY]
    assert audit == [] and called == []


def test_qa_estimate_rejects_query_outside_the_strict_allowlist(admin_app):
    """price/route/mode/identity stay server-owned; gaps and duplicates are rejected."""
    client, _, audit, called, _ = admin_app
    qa_catalog(admin_app)
    c, base = client(), "?revision=1&resolution=1K&budgetRub=8.00"
    extra = ("&model=acme/cheap", "&provider=other", "&route=automatic", "&mode=image_to_image",
             "&user_id=7", "&priceRub=0.01", "&revision=1", "&output=2")
    bad = [base + item for item in extra] + ["", "?", "?revision=1", "?resolution=1K", "?budgetRub=8.00",
        "?revision=1&resolution=16K&budgetRub=8.00", "?revision=abc&resolution=1K&budgetRub=8.00",
        "?revision=-1&resolution=1K&budgetRub=8.00", "?revision=1&revision=1&resolution=1K&budgetRub=8.00"]
    for query in bad:
        assert qa_get(c, query).status_code == 422, query
    assert audit == [] and called == []


def test_qa_estimate_is_exact_revision_and_priced_from_real_catalogue(admin_app):
    """Only a revision mismatch conflicts; every size is priced from persisted data."""
    client, store, audit, called, db = admin_app
    from backend.app.services.polza_catalog import record_refresh_failure

    store.set(KEY_NAME, FAKE)
    qa_catalog(admin_app)
    c = client()
    for resolution, cost in QA_RATES.items():
        body = qa_get(c, f"?revision=1&resolution={resolution}&budgetRub=100")
        assert body.status_code == 200, resolution
        assert (body.json()["canEstimate"], body.json()["estimatedCostRub"]) == (True, cost), resolution
        assert body.json()["canDispatch"] is False
    # A budget below the exact price is closed and never rounded away.
    tight = qa_get(c, "?revision=1&resolution=1K&budgetRub=2.99")
    assert tight.json()["blocker"] == "POLZA_QA_OVER_BUDGET" and tight.json()["canEstimate"] is False
    assert tight.json()["estimatedCostRub"] == "3.00"
    assert qa_get(c, "?revision=1&resolution=1K&budgetRub=3.00").json()["canEstimate"] is True
    # Only a changed catalogue revision is a conflict.
    stale = qa_get(c, "?revision=99&resolution=1K&budgetRub=8.00")
    assert (stale.status_code, stale.json()["blocker"]) == (409, "POLZA_QA_CATALOG_REVISION_STALE")
    assert stale.json()["canEstimate"] is False and stale.json()["canDispatch"] is False
    # Other blockers stay 200 with an explicit safe machine status.
    for query, code in (("?revision=1&resolution=8K&budgetRub=8.00", "POLZA_QA_OVER_BUDGET"),
                        ("?revision=1&resolution=1K&budgetRub=not-a-number", "POLZA_QA_BUDGET_INVALID")):
        body = qa_get(c, query)
        assert (body.status_code, body.json()["blocker"]) == (200, code), query
        assert body.json()["canEstimate"] is False and body.json()["canDispatch"] is False
    with db() as conn:
        record_refresh_failure(conn, "POLZA_CATALOG_UNREACHABLE", now=datetime.now(timezone.utc).isoformat())
    # A failed refresh keeps the last good revision, so the same revision is still exact.
    failed = qa_get(c, "?revision=1&resolution=1K&budgetRub=8.00")
    assert failed.status_code == 200 and failed.json()["blocker"] == "POLZA_QA_CATALOG_REFRESH_FAILED"
    assert failed.json()["canDispatch"] is False and failed.json()["estimatedCostRub"] is None
    assert FAKE not in tight.text and "pza_" not in tight.text and "Traceback" not in tight.text
    assert "sqlite" not in tight.text.lower()
    assert audit == [] and called == [] and store.get(KEY_NAME) == FAKE
