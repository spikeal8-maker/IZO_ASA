"""Advance one admitted Polza image job without another supplier submit."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace
from decimal import Decimal
import logging
import os
import sqlite3
import stat

from ..integrations.polza import PolzaTransportError
from ..integrations.polza_balance import check_polza_key
from ..integrations.polza_health import for_application
from ..security.secret_store import SecretStoreError
from ..integrations.polza_media import PolzaImagePrivateTransport, PolzaImageStatus, SOCKET_ENV, SOCKET_PATH, submit_evidence, validate_image_prompt
from . import generation_recovery, polza_image_dispatch as fence
from .polza_image_artifact import PolzaImageFiles, save_verified_image
from .polza_catalog import PolzaCatalogError
from .polza_media_access import audiences
from .polza_image_quote import MODEL_ID, NANO_BANANA_ID, ImageQuote, published_image_policy, quote_image

LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Outcome:
    status: str
    supplier_id: str | None = None
    cost_rub: Decimal | None = None
    files: PolzaImageFiles | None = None


def resolution_allowed(req, plan, resolution, allowed) -> bool:
    """A published fixed-price Free image uses its own format, never the local HD picker."""
    return resolution in allowed or (
        plan == "free" and req.provider == "polza" and req.mode == "text_to_image"
        and req.modelProfile in (MODEL_ID, NANO_BANANA_ID) and resolution == "sq-hd"
    )


def _require_image_request(req, user_id: str, api_key: str) -> None:
    if user_id == "demo_user":
        raise PermissionError("POLZA_IMAGE_REQUIRES_PAID_BALANCE")
    validate_image_prompt(req.prompt)
    if (req.mode != "text_to_image" or req.modelProfile not in (MODEL_ID, NANO_BANANA_ID) or (req.width, req.height) != (1024, 1024)
            or any((req.inputImage1, req.inputImage2, req.inputImages, req.maskImage, req.outpaintMask,
                    req.canvas, req.outpaint, req.loras, req.negativePrompt))):
        raise ValueError("POLZA_IMAGE_UNSUPPORTED_REQUEST")
    if (os.getenv("IZO_POLZA_IMAGE_ADMISSION_ENABLED") != "1"
            or (req.modelProfile == NANO_BANANA_ID and os.getenv("IZO_POLZA_NANO_BANANA_ADMISSION_ENABLED") != "1")):
        raise PermissionError("POLZA_IMAGE_DISABLED")
    if req.modelProfile == NANO_BANANA_ID:
        qa_owner = os.getenv("IZO_POLZA_NANO_BANANA_QA_OWNER")
        if qa_owner and user_id != qa_owner:
            raise PermissionError("POLZA_IMAGE_DISABLED")
    try:
        relay_ready = os.getenv(SOCKET_ENV) == SOCKET_PATH and stat.S_ISSOCK(os.stat(SOCKET_PATH).st_mode)
    except OSError:
        relay_ready = False
    if not relay_ready:
        raise PermissionError("POLZA_IMAGE_RELAY_OFFLINE")
    try:
        PolzaImagePrivateTransport(api_key=api_key, model=req.modelProfile.removeprefix("polza:"))
    except PolzaTransportError:
        raise PermissionError("POLZA_IMAGE_RELAY_OFFLINE") from None


def _owner_access(conn, user_id: str, model_id: str):
    plans = tuple(dict.fromkeys(published_image_policy(conn, model_id=model_id)["plans"]))
    grants = audiences(conn, user_id)
    if not grants:
        raise PermissionError("POLZA_IMAGE_PLAN_UNAVAILABLE")
    match = next((p for p in grants if p in plans), None)
    return match, plans


def admission_preflight(conn, *, req, user_id: str, expected_quote: str | None, api_key: str) -> ImageQuote:
    """Check user selection without network or financial side effects."""
    _require_image_request(req, user_id, api_key)
    plan, _ = _owner_access(conn, user_id, req.modelProfile)
    if not plan:
        raise PermissionError("POLZA_IMAGE_PLAN_UNAVAILABLE")
    result = replace(quote_image(conn, plan=plan, model_id=req.modelProfile), account_scope=user_id)
    if expected_quote is not None and expected_quote != result.fingerprint:
        raise PermissionError("POLZA_IMAGE_QUOTE_CHANGED")
    return result


def _context(conn, job_id, user_id):
    ledger_id = fence.ledger_for_job(conn, job_id=job_id, user_id=user_id)
    _, fingerprint, meta = fence._row(conn, job_id, user_id, ledger_id)
    billing = meta["billing"]
    return ledger_id, fingerprint, Decimal(billing["quote_rub"]), billing["model_id"]


async def advance(
    connect: Callable[[], sqlite3.Connection], *, job_id: str, user_id: str, prompt: str,
    transport, save_original: Callable, create_thumbnail: Callable,
) -> Outcome:
    """One bounded advance, no fallback, refund, long poll or state eviction."""
    with closing(connect()) as conn:
        ledger_id, fingerprint, quote, model_id = _context(conn, job_id, user_id)
    key = {"job_id": job_id, "user_id": user_id, "ledger_id": ledger_id}
    decision = fence.claim(connect, **key, fingerprint=fingerprint, model_id=model_id, quote_rub=quote)
    if decision.action == "hold":
        return Outcome("hold")
    if decision.action == "failed":
        return Outcome("provider_failed", decision.supplier_id, decision.actual_rub)
    if decision.action == "completed":
        completed = PolzaImageStatus(decision.supplier_id, "completed", None, decision.actual_rub)
        return await _artifact(completed, transport, quote, job_id, save_original, create_thumbnail)
    if decision.action == "send":
        try:
            status = await transport.submit(prompt)
        except (PolzaTransportError, ValueError) as exc:
            fence.mark_unknown(connect, **key, token=decision.token, evidence=submit_evidence(exc))
            return Outcome("hold")
        if not fence.remember_supplier_id(connect, **key, token=decision.token, supplier_id=status.id):
            return Outcome("hold")
    else:
        try:
            status = await transport.status(decision.supplier_id)
        except (PolzaTransportError, ValueError):
            return Outcome("awaiting_provider", decision.supplier_id)
        if status.id != decision.supplier_id:
            return Outcome("hold")
    if status.status in {"pending", "processing"}:
        return Outcome("awaiting_provider", status.id)
    try:
        recorded = fence.record_terminal(connect, **key, supplier_id=status.id, state=status.status, actual_rub=status.cost_rub)
    except ValueError:
        return Outcome("receipt_review", status.id)
    if not recorded:
        return Outcome("hold", status.id)
    if status.status == "failed":
        return Outcome("provider_failed", status.id, status.cost_rub)
    return await _artifact(status, transport, quote, job_id, save_original, create_thumbnail)


async def _artifact(status, transport, quote, job_id, save_original, create_thumbnail):
    if status.cost_rub is None or status.cost_rub > quote:
        return Outcome("receipt_review", status.id, status.cost_rub)
    try:
        data = await transport.download(status.id)
        files = save_verified_image(data, job_id, save_original=save_original, create_thumbnail=create_thumbnail)
    except (OSError, ValueError, PolzaTransportError):
        return Outcome("awaiting_artifact", status.id, status.cost_rub)
    return Outcome("ready", status.id, status.cost_rub, files)


def app_quote(error, key, conn: sqlite3.Connection, req, user_id: str, expected_quote: str | None = None,
              *, state=None):
    try:
        quote = admission_preflight(conn, req=req, user_id=user_id, expected_quote=expected_quote,
            api_key=_key_or_empty(key))
        if state is not None and not _available(state, key, quote.supplier_rub):
            raise PermissionError("POLZA_IMAGE_FUNDS_UNVERIFIED")
        return quote
    except (PermissionError, ValueError, PolzaCatalogError) as exc:
        code = str(exc)
        if code == "POLZA_IMAGE_QUOTE_CHANGED":
            raise error(409, code) from None
        if code in {"POLZA_MEDIA_PROMPT_INVALID", "POLZA_IMAGE_UNSUPPORTED_REQUEST"}:
            raise error(422, "POLZA_IMAGE_INVALID_REQUEST") from None
        LOG.info("Polza image availability check rejected: %s", code)
        raise error(503, "IMAGE_GENERATION_UNAVAILABLE") from None


async def app_submit_ready(key) -> bool:
    if os.getenv("IZO_POLZA_IMAGE_ADMISSION_ENABLED") != "1":
        return False
    try:
        return await PolzaImagePrivateTransport(api_key=_key_or_empty(key)).ready()
    except PolzaTransportError:
        return False


async def require_submit_ready(error, key) -> None:
    if not await app_submit_ready(key):
        raise error(503, "IMAGE_GENERATION_UNAVAILABLE")


def _key_or_empty(key) -> str:
    try:
        return key() or ""
    except SecretStoreError:
        return ""


def _available(state, key, amount: Decimal) -> bool:
    health = getattr(state, "izo_polza_provider_health", None)
    return health is not None and health.allows_new(_key_or_empty(key), amount)


async def app_ready_quote(error, key, connect, state, req, user_id: str,
                          expected_quote: str | None = None) -> ImageQuote:
    """Validate current eligibility before a read-only refresh, then recheck quote and budget."""
    def local_quote(*, use_health: bool):
        with closing(connect()) as conn:
            return app_quote(error, key, conn, req, user_id, expected_quote,
                             state=state if use_health else None)

    await asyncio.to_thread(local_quote, use_health=False)
    await _refresh_image_health(error, key, state)
    return await asyncio.to_thread(local_quote, use_health=True)


async def _refresh_image_health(error, key, state) -> None:
    await require_submit_ready(error, key)
    health = for_application(state)

    async def current_key() -> str:
        return await asyncio.to_thread(_key_or_empty, key)

    await health.refresh(current_key, check_polza_key)


async def app_ready_offer(error, key, connect, state, req, user_id: str, tariff_config) -> dict[str, object]:
    """Read-only offer for the current trusted account; another plan never grants a quote."""
    def local_offer(use_health: bool):
        with closing(connect()) as conn:
            try:
                _require_image_request(req, user_id, _key_or_empty(key))
                plan, plans = _owner_access(conn, user_id, req.modelProfile)
                quote = quote_image(conn, plan=plan or plans[0], model_id=req.modelProfile)
                if use_health and not _available(state, key, quote.supplier_rub):
                    raise PermissionError("POLZA_IMAGE_FUNDS_UNVERIFIED")
                if plan:
                    return public_quote(replace(quote, account_scope=user_id))
                tariff_details = tariff_config(conn)
                labels = {
                    allowed: tariff_details[allowed]["title"].strip()
                    for allowed in plans if allowed != "admin" and isinstance(tariff_details.get(allowed, {}).get("title"), str)
                    and tariff_details[allowed]["title"].strip()
                }
                if not labels:
                    raise PermissionError("POLZA_IMAGE_NO_PUBLIC_TARIFF")
                return {"model": quote.model_id, "availability": "plan_locked", "requiredPlans": list(labels),
                        "requiredPlanLabels": labels, "unit": "image"}
            except (PermissionError, ValueError, PolzaCatalogError) as exc:
                if str(exc) in {"POLZA_MEDIA_PROMPT_INVALID", "POLZA_IMAGE_UNSUPPORTED_REQUEST"}:
                    raise error(422, "POLZA_IMAGE_INVALID_REQUEST") from None
                LOG.info("Polza image availability check rejected: %s", str(exc))
                raise error(503, "IMAGE_GENERATION_UNAVAILABLE") from None

    await asyncio.to_thread(local_offer, False)
    await _refresh_image_health(error, key, state)
    return await asyncio.to_thread(local_offer, True)


def admission_billing(conn, req, user_id, expected_quote, *, quote, alternate, error):
    """Select the billing record and enforce the bound under the admission writer lock."""
    if req.provider != "polza":
        return alternate
    current = quote(conn, req, user_id, expected_quote)
    active = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE provider='polza' AND status IN ('queued','running','uploading')",
    ).fetchone()[0]
    if active >= generation_recovery.POLZA_IMAGE_QUEUE_LIMIT:
        raise error(429, "IMAGE_GENERATION_QUEUE_FULL")
    return current.ledger_snapshot()


def check_paid_reservation(conn, req, user_id, expected_quote, *, charge, credits, quote, error) -> None:
    if req.provider != "polza":
        return
    if int(charge["balance_part"]) != credits:
        raise error(403, "PAID_BALANCE_REQUIRED")
    # Billing may have changed the effective plan while reconciling tariff state.
    quote(conn, req, user_id, expected_quote)


async def advance_from_app(connect, key, save_original, create_thumbnail, job_id, user_id, prompt):
    try:
        with closing(connect()) as conn:
            _, _, _, model_id = _context(conn, job_id, user_id)
        transport = PolzaImagePrivateTransport(api_key=key(), model=model_id.removeprefix("polza:"))
        if not await transport.ready():
            return Outcome("awaiting_readiness")
    except PolzaTransportError:
        return Outcome("awaiting_readiness")
    except (ValueError, KeyError, ArithmeticError):
        return Outcome("hold")
    return await advance(connect, job_id=job_id, user_id=user_id, prompt=prompt,
                         transport=transport,
                         save_original=save_original, create_thumbnail=create_thumbnail)


def requeue(job_id, owner_queue, current_queue, worker_started) -> None:
    def add() -> None:
        if current_queue() is owner_queue and worker_started():
            owner_queue.put_nowait(job_id)

    asyncio.get_running_loop().call_later(5.0, add)


def public_quote(quote: ImageQuote) -> dict[str, object]:
    return {"model": quote.model_id, "quote": quote.fingerprint, "tokens": quote.tokens,
            "priceRub": format(quote.retail_rub, "f"), "unit": "image"}
