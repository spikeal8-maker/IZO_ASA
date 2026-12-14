"""Isolated read-only admin QA estimate for the reference Nano Banana 3 model.

Closed planner: exact Decimal cost or a specific blocker; never a permit,
dispatch, price choice, or paid access. Pure, typed, no runtime wiring.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import MappingProxyType
from typing import Any, Literal, Mapping

REFERENCE_MODEL_ID = "google/gemini-nano-banana-3"
REQUIRED_MODE = "text_to_image"
VALID_RESOLUTIONS = frozenset({"1K", "2K", "4K", "8K"})
EVIDENCE_MAX_AGE = timedelta(hours=6)
OPAQUE_REF_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
MAX_AMOUNT = Decimal("1000000")


@dataclass(frozen=True)
class SupplierEvidence:
    """Server-owned typed struct for supplier pricing evidence."""
    model_id: str; provider: str; route: str; mode: str; resolution: str
    outputs: int; input_refs: int; currency: str; price_rub: Decimal
    observed_at: datetime; pricing_ref: str; receipt_ref: str | None = None


@dataclass(frozen=True)
class EstimateResult:
    """Closed result: can_dispatch is always False, no permit exists."""
    can_estimate: bool; estimated_cost_rub: Decimal | None; over_budget: bool
    can_dispatch: Literal[False]; blocker_code: str | None; blocker_detail: str | None


@dataclass(frozen=True)
class CatalogQaBinding:
    """One trusted catalogue observation bound to the reference model.

    Prices are read only from the snapshot's strict resolution table; the
    opaque ``pricing_ref`` ties evidence to the exact catalog revision.
    """
    observed_at: datetime; revision: int; prices: Mapping[str, Decimal]; pricing_ref: str

    def evidence_for(self, resolution: str) -> SupplierEvidence:
        """Typed evidence for one resolution, bound to this observation."""
        return SupplierEvidence(
            model_id=REFERENCE_MODEL_ID, provider="mie", route="mie",
            mode=REQUIRED_MODE, resolution=resolution, outputs=1,
            input_refs=0, currency="RUB", price_rub=self.prices[resolution],
            observed_at=self.observed_at, pricing_ref=self.pricing_ref, receipt_ref=None,
        )


def _closed(blocker: str, detail: str, cost: Decimal | None = None, over: bool = False) -> EstimateResult:
    return EstimateResult(False, cost, over, False, blocker, detail)


def _parse_price_decimal(value: Any) -> Decimal | None:
    """Price must be EXACT Decimal type only, finite, positive, <= MAX_AMOUNT."""
    if type(value) is not Decimal: return None
    return value if value.is_finite() and 0 < value <= MAX_AMOUNT and value.as_tuple().exponent >= -8 else None


def _parse_budget_decimal(value: Any) -> Decimal | None:
    """Budget accepts Decimal or strictly parsed decimal string/integer."""
    if isinstance(value, bool): return None
    if type(value) is Decimal: num = value
    elif type(value) is str:
        if not re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,8})?", value): return None
        num = Decimal(value)
    elif type(value) is int and 0 < value <= 1000000: num = Decimal(value)
    else: return None
    return _parse_price_decimal(num)


def estimate_admin_qa_cost(
    *, actor_role: str, model_id: str, provider: str, route: str, mode: str,
    outputs: int, input_refs: int, resolution: str, evidence: Any,
    budget_max_rub: Any, now: datetime | None = None,
) -> EstimateResult:
    """Compute a closed, read-only admin QA estimate.

    Validates role, exact model profile, resolution, supplier evidence
    (fresh, positive Decimal, opaque refs) and budget. Returns exact cost
    or a specific blocker. ``can_dispatch`` is always False.
    """
    now = datetime.now(timezone.utc) if now is None else now
    if actor_role != "admin": return _closed("POLZA_QA_ROLE_DENIED", "Only admin role is permitted for QA estimation")
    if model_id != REFERENCE_MODEL_ID or provider != "mie" or route != "mie" or mode != REQUIRED_MODE:
        return _closed("POLZA_QA_MODEL_MISMATCH", "Does not match reference Nano Banana 3 profile")
    if type(outputs) is not int or outputs != 1:
        return _closed("POLZA_QA_MODEL_MISMATCH", "Outputs must be exactly 1")
    if type(input_refs) is not int or input_refs != 0:
        return _closed("POLZA_QA_MODEL_MISMATCH", "Input refs must be exactly 0")
    if type(resolution) is not str or resolution not in VALID_RESOLUTIONS: return _closed("POLZA_QA_RESOLUTION_INVALID", "Resolution must be one of: " + ", ".join(sorted(VALID_RESOLUTIONS)))
    if evidence is None: return _closed("POLZA_QA_EVIDENCE_MISSING", "Supplier evidence is required")
    if type(evidence) is not SupplierEvidence: return _closed("POLZA_QA_EVIDENCE_INVALID", "Evidence must be SupplierEvidence instance")
    if (evidence.model_id != REFERENCE_MODEL_ID or evidence.provider != "mie" or evidence.route != "mie" or evidence.mode != REQUIRED_MODE
            or evidence.resolution != resolution or type(evidence.outputs) is not int or evidence.outputs != outputs
            or type(evidence.input_refs) is not int or evidence.input_refs != input_refs or evidence.currency != "RUB"):
        return _closed("POLZA_QA_EVIDENCE_MISMATCH", "Evidence does not match requested profile")
    cost = _parse_price_decimal(evidence.price_rub)
    if cost is None: return _closed("POLZA_QA_EVIDENCE_INVALID_PRICE", "Price must be an exact positive Decimal (finite, <= 1000000, max 8 decimals)")
    if type(now) is not datetime or now.utcoffset() is None: return _closed("POLZA_QA_INVALID_NOW", "Current time must be timezone-aware")
    ts = evidence.observed_at
    if type(ts) is not datetime or ts.utcoffset() is None: return _closed("POLZA_QA_EVIDENCE_INVALID_TIMESTAMP", "Timestamp must be timezone-aware")
    if ts > now or now - ts > EVIDENCE_MAX_AGE: return _closed("POLZA_QA_EVIDENCE_STALE", "Evidence is stale or in the future")
    if not isinstance(evidence.pricing_ref, str) or not OPAQUE_REF_RE.fullmatch(evidence.pricing_ref):
        return _closed("POLZA_QA_EVIDENCE_INVALID_PRICING_REF", "Pricing reference must be opaque bounded [A-Za-z0-9._:-]")
    if evidence.receipt_ref is not None and (not isinstance(evidence.receipt_ref, str) or not OPAQUE_REF_RE.fullmatch(evidence.receipt_ref)):
        return _closed("POLZA_QA_EVIDENCE_INVALID_RECEIPT_REF", "Receipt reference must be opaque bounded [A-Za-z0-9._:-]")
    if budget_max_rub is None: return _closed("POLZA_QA_BUDGET_MISSING", "Operator budget is required")
    budget = _parse_budget_decimal(budget_max_rub)
    if budget is None: return _closed("POLZA_QA_BUDGET_INVALID", "Budget must be a Decimal or strictly parsed decimal string/integer (finite, > 0, <= 1000000)")
    if cost > budget: return _closed("POLZA_QA_OVER_BUDGET", f"Estimated cost {cost} RUB exceeds budget {budget} RUB", cost, True)
    return EstimateResult(True, cost, False, False, "POLZA_QA_VENDOR_HARD_CAP_UNVERIFIED",
                          "Local budget check passed but no supplier pre-dispatch cap verified; no real generation permitted")


# Bound to the reviewed normalized snapshot, not to values submitted by an operator.
def catalog_qa_binding(
    *, state: Any, expected_revision: Any, now: datetime | None = None,
) -> CatalogQaBinding | tuple[str, str]:
    if type(state) is not dict or set(state) != {"revision", "fetchedAt", "lastError", "rows"}:
        return ("POLZA_QA_CATALOG_STATE_INVALID", "Invalid catalogue snapshot")
    revision = state["revision"]
    if type(revision) is not int or not 1 <= revision < 2**53 - 1:
        return ("POLZA_QA_CATALOG_REVISION_INVALID", "Invalid catalogue revision")
    if type(expected_revision) is not int or expected_revision != revision:
        return ("POLZA_QA_CATALOG_REVISION_STALE", "Catalogue revision changed")
    if state["lastError"] is not None:
        return ("POLZA_QA_CATALOG_REFRESH_FAILED", "Last catalogue refresh failed")
    now = datetime.now(timezone.utc) if now is None else now
    if type(now) is not datetime or now.utcoffset() is None:
        return ("POLZA_QA_INVALID_NOW", "Current time must be timezone-aware")
    try:
        ts = datetime.fromisoformat(state["fetchedAt"])
        fresh = ts.utcoffset() is not None and timedelta(0) <= now - ts <= EVIDENCE_MAX_AGE
    except (TypeError, ValueError, OverflowError):
        fresh = False
    if not fresh:
        return ("POLZA_QA_CATALOG_STALE", "Catalogue timestamp is stale or invalid")
    rows = state["rows"]
    if type(rows) is not list:
        return ("POLZA_QA_CATALOG_ROWS_INVALID", "Invalid catalogue rows")
    candidates = [row for row in rows if type(row) is dict and row.get("upstreamId") == REFERENCE_MODEL_ID]
    if len(candidates) != 1:
        code = "DUPLICATE" if candidates else "MISSING"
        return (f"POLZA_QA_CATALOG_MODEL_{code}", "Expected exactly one Nano Banana 3 model")
    rates = _resolution_table(candidates[0])
    if rates is None:
        return ("POLZA_QA_CATALOG_TABLE_INVALID", "Missing exact MIE resolution rates")
    return CatalogQaBinding(ts, revision, MappingProxyType(rates), f"catalog_rev_{revision}")


def _resolution_table(row: dict) -> dict[str, Decimal] | None:
    example = row.get("catalogResolutionExample")
    if (row.get("modelType") != "image" or row.get("currency") != "RUB"
            or row.get("pricingVerified") is not False or type(example) is not dict
            or set(example) != {"route", "mode", "refs", "rates"}
            or example["route"] != "mie" or example["mode"] != REQUIRED_MODE
            or type(example["refs"]) is not int or example["refs"] != 0):
        return None
    rates = example["rates"]
    if type(rates) is not list or len(rates) != len(VALID_RESOLUTIONS):
        return None
    result: dict[str, Decimal] = {}
    for rate in rates:
        if type(rate) is not dict or set(rate) != {"resolution", "amount"}:
            return None
        size, amount = rate["resolution"], rate["amount"]
        if type(size) is not str or size not in VALID_RESOLUTIONS or size in result:
            return None
        if type(amount) is not str or not re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,8})?", amount):
            return None
        number = _parse_price_decimal(Decimal(amount))
        if number is None:
            return None
        result[size] = number
    return result


def estimate_admin_qa_cost_from_catalog(
    *, state: Any, expected_revision: Any, resolution: str,
    actor_role: str, budget_max_rub: Any, now: datetime | None = None,
) -> EstimateResult:
    if actor_role != "admin":
        return _closed("POLZA_QA_ROLE_DENIED", "Only admin role is permitted for QA estimation")
    binding = catalog_qa_binding(state=state, expected_revision=expected_revision, now=now)
    if type(binding) is tuple:
        return _closed(*binding)
    if type(resolution) is not str or resolution not in VALID_RESOLUTIONS:
        return _closed("POLZA_QA_RESOLUTION_INVALID", "Unknown reference resolution")
    return estimate_admin_qa_cost(
        actor_role=actor_role, model_id=REFERENCE_MODEL_ID, provider="mie", route="mie",
        mode=REQUIRED_MODE, outputs=1, input_refs=0, resolution=resolution,
        evidence=binding.evidence_for(resolution), budget_max_rub=budget_max_rub, now=now,
    )
