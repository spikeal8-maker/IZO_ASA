"""Focused tests for the isolated admin QA estimate service."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.services.polza_admin_qa_estimate import (
    EVIDENCE_MAX_AGE, REFERENCE_MODEL_ID, REQUIRED_MODE,
    SupplierEvidence, estimate_admin_qa_cost,
)

NOW = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
FRESH = NOW - timedelta(minutes=30)
EVIDENCE = SupplierEvidence(
    model_id=REFERENCE_MODEL_ID, provider="mie", route="mie", mode=REQUIRED_MODE,
    resolution="1K", outputs=1, input_refs=0, currency="RUB",
    price_rub=Decimal("4.50"), observed_at=FRESH, pricing_ref="catalogue_rev_123"
)
BUDGET = Decimal("10.00")
BASE = {"actor_role": "admin", "model_id": REFERENCE_MODEL_ID, "provider": "mie",
        "route": "mie", "mode": REQUIRED_MODE, "outputs": 1,
        "input_refs": 0, "resolution": "1K", "evidence": EVIDENCE,
        "budget_max_rub": BUDGET, "now": NOW}


@pytest.mark.parametrize(("field", "value", "code"), [
    ("actor_role", "user", "ROLE_DENIED"), ("actor_role", "Admin", "ROLE_DENIED"),
    ("model_id", "google/other", "MODEL_MISMATCH"), ("provider", "other", "MODEL_MISMATCH"),
    ("route", "other", "MODEL_MISMATCH"), ("mode", "image_to_image", "MODEL_MISMATCH"),
    ("outputs", 2, "MODEL_MISMATCH"), ("outputs", True, "MODEL_MISMATCH"),
    ("outputs", 1.0, "MODEL_MISMATCH"), ("input_refs", 1, "MODEL_MISMATCH"),
    ("input_refs", False, "MODEL_MISMATCH"), ("input_refs", 0.0, "MODEL_MISMATCH"),
    ("resolution", "4K", "EVIDENCE_MISMATCH"), ("resolution", "16K", "RESOLUTION_INVALID"),
    ("evidence", None, "EVIDENCE_MISSING"), ("evidence", {}, "EVIDENCE_INVALID"),
    ("now", NOW.replace(tzinfo=None), "INVALID_NOW"), ("budget_max_rub", None, "BUDGET_MISSING"),
    ("budget_max_rub", Decimal("0"), "BUDGET_INVALID"), ("budget_max_rub", -1, "BUDGET_INVALID"),
])
def test_bad_request_is_closed(field, value, code):
    result = estimate_admin_qa_cost(**{**BASE, field: value})
    assert not result.can_estimate and not result.can_dispatch
    assert result.blocker_code == f"POLZA_QA_{code}"


@pytest.mark.parametrize(("field", "value", "code"), [
    ("price_rub", Decimal("0"), "INVALID_PRICE"), ("price_rub", Decimal("-1"), "INVALID_PRICE"),
    ("price_rub", Decimal("1000001"), "INVALID_PRICE"), ("price_rub", "4.50", "INVALID_PRICE"),
    ("price_rub", Decimal("NaN"), "INVALID_PRICE"), ("price_rub", Decimal("Infinity"), "INVALID_PRICE"),
    ("observed_at", NOW - EVIDENCE_MAX_AGE - timedelta(seconds=1), "STALE"),
    ("observed_at", NOW + timedelta(seconds=1), "STALE"),
    ("observed_at", FRESH.replace(tzinfo=None), "INVALID_TIMESTAMP"),
    ("pricing_ref", "", "INVALID_PRICING_REF"), ("pricing_ref", "bad ref!", "INVALID_PRICING_REF"),
    ("receipt_ref", "bad receipt!", "INVALID_RECEIPT_REF"),
])
def test_bad_evidence_is_closed(field, value, code):
    evidence = SupplierEvidence(**{**EVIDENCE.__dict__, field: value})
    result = estimate_admin_qa_cost(**{**BASE, "evidence": evidence})
    assert not result.can_estimate and not result.can_dispatch
    assert result.blocker_code == f"POLZA_QA_EVIDENCE_{code}"


@pytest.mark.parametrize("budget", [10, "10.00", Decimal("4.50")])
def test_valid_estimate_still_not_permission(budget):
    result = estimate_admin_qa_cost(**{**BASE, "budget_max_rub": budget})
    assert result.can_estimate and result.estimated_cost_rub == Decimal("4.50")
    assert not result.can_dispatch and result.blocker_code == "POLZA_QA_VENDOR_HARD_CAP_UNVERIFIED"
    assert "no real generation permitted" in result.blocker_detail


def test_over_budget_is_not_permission():
    result = estimate_admin_qa_cost(**{**BASE, "budget_max_rub": "3.00"})
    assert result.over_budget and not result.can_dispatch and not result.can_estimate
    assert result.estimated_cost_rub == Decimal("4.50")
    assert result.blocker_code == "POLZA_QA_OVER_BUDGET"


@pytest.mark.parametrize(("field", "value", "code"), [
    ("outputs", True, "POLZA_QA_EVIDENCE_MISMATCH"),
    ("input_refs", 0.0, "POLZA_QA_EVIDENCE_MISMATCH"),
    ("price_rub", Decimal("4.000000001"), "POLZA_QA_EVIDENCE_INVALID_PRICE"),
    ("receipt_ref", "receipt_ok\n", "POLZA_QA_EVIDENCE_INVALID_RECEIPT_REF"),
])
def test_evidence_rejects_noncanonical_values(field, value, code):
    evidence = SupplierEvidence(**{**EVIDENCE.__dict__, field: value})
    assert estimate_admin_qa_cost(**{**BASE, "evidence": evidence}).blocker_code == code


@pytest.mark.parametrize("value", [Decimal("4.500000001"), Decimal("NaN"), Decimal("Infinity"), "10.", "10\n", "??"])
def test_budget_rejects_noncanonical_values(value):
    assert estimate_admin_qa_cost(**{**BASE, "budget_max_rub": value}).blocker_code == "POLZA_QA_BUDGET_INVALID"


def test_invalid_now_and_resolution_types_close():
    assert estimate_admin_qa_cost(**{**BASE, "now": "2026-12-14"}).blocker_code == "POLZA_QA_INVALID_NOW"
    assert estimate_admin_qa_cost(**{**BASE, "resolution": []}).blocker_code == "POLZA_QA_RESOLUTION_INVALID"


from copy import deepcopy
import sqlite3

from app.integrations.polza import parse_polza_models
from app.services.polza_admin_qa_estimate import catalog_qa_binding, estimate_admin_qa_cost_from_catalog
from app.services.polza_catalog import catalog_state, save_refreshed
from app.services.polza_catalog_supplier_rates import with_catalog_supplier_rates


def real_state():
    rates = {"1K": "3.00", "2K": "4.50", "4K": "6.75", "8K": "13.50"}
    tiers = [{"conditions": [], "cost_rub": "13.50"}]
    tiers += [{"conditions": [f"image_resolution={key}"], "cost_rub": value} for key, value in rates.items()]
    raw = {"id": REFERENCE_MODEL_ID, "type": "image",
           "top_provider": {"name": "mie", "pricing": {"currency": "RUB", "tiers": tiers}},
           "endpoints": ["/api/v1/media", "/api/v1/images/generations"],
           "parameters": {"image_resolution": {"values": list(rates)}}}
    payload = {"data": [raw]}
    rows = with_catalog_supplier_rates(payload, parse_polza_models(payload))
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE admin_settings(key TEXT PRIMARY KEY, value_json TEXT, updated_at TEXT)")
        save_refreshed(conn, rows, now=FRESH.isoformat())
        return catalog_state(conn)


def estimate(state, **options):
    args = {"expected_revision": 1, "resolution": "4K", "actor_role": "admin",
            "budget_max_rub": "8.00", "now": NOW, **options}
    return estimate_admin_qa_cost_from_catalog(state=state, **args)


@pytest.mark.parametrize(("size", "cost"), [("1K", "3.00"), ("4K", "6.75")])
def test_estimate_uses_real_normalized_catalogue_at_selected_size(size, cost):
    state = real_state()
    binding = catalog_qa_binding(state=state, expected_revision=1, now=NOW)
    with pytest.raises(TypeError):
        binding.prices[size] = Decimal("1.00")
    result = estimate(state, resolution=size)
    assert result.can_estimate and not result.can_dispatch
    assert (result.estimated_cost_rub, result.blocker_code) == (Decimal(cost), "POLZA_QA_VENDOR_HARD_CAP_UNVERIFIED")


@pytest.mark.parametrize(("overlay", "options", "code"), [
    ({"revision": 0}, {}, "CATALOG_REVISION_INVALID"),
    ({}, {"expected_revision": 99}, "CATALOG_REVISION_STALE"),
    ({"lastError": {"code": "X"}}, {}, "CATALOG_REFRESH_FAILED"),
    ({"fetchedAt": "bad"}, {}, "CATALOG_STALE"),
    ({"fetchedAt": (NOW + timedelta(seconds=1)).isoformat()}, {}, "CATALOG_STALE"),
    ({"fetchedAt": (NOW - timedelta(hours=7)).isoformat()}, {}, "CATALOG_STALE"),
    ({"rows": []}, {}, "CATALOG_MODEL_MISSING"),
    ({}, {"actor_role": "user"}, "ROLE_DENIED"),
    ({}, {"resolution": "16K"}, "RESOLUTION_INVALID"),
    ({}, {"resolution": "8K"}, "OVER_BUDGET"),
])
def test_catalog_estimate_has_explicit_closed_outcome(overlay, options, code):
    result = estimate({**real_state(), **overlay}, **options)
    assert not result.can_estimate and not result.can_dispatch
    assert result.blocker_code == f"POLZA_QA_{code}"


@pytest.mark.parametrize(("target", "field", "value"), [
    ("row", "currency", "USD"), ("table", "route", "automatic"),
    ("table", "mode", "image_to_image"), ("table", "refs", False),
    ("rate", "resolution", "2K"), ("rate", "amount", " 3.00"),
    ("rate", "amount", "3e0"), ("rate", "amount", "0"),
])
def test_mixed_or_duplicate_exact_rate_is_not_evidence(target, field, value):
    state = real_state()
    row = state["rows"][0]
    table = row["catalogResolutionExample"]
    {"row": row, "table": table, "rate": table["rates"][0]}[target][field] = value
    assert estimate(state).blocker_code == "POLZA_QA_CATALOG_TABLE_INVALID"


def test_duplicate_model_is_not_evidence():
    state = real_state()
    state["rows"].append(deepcopy(state["rows"][0]))
    assert estimate(state).blocker_code == "POLZA_QA_CATALOG_MODEL_DUPLICATE"
