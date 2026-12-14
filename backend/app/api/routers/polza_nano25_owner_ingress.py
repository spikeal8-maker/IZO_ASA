"""Explicit private Nano admission over existing IZO storage and accounting."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hmac
import re
import sqlite3
from typing import Any
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from ...integrations.polza import PolzaTransportError
from ...integrations.polza_balance import check_polza_key
from ...integrations.polza_health import for_application
from ...integrations.polza_media import PolzaNano25PrivateTransport, validate_image_prompt
from ...security.secret_store import SecretStoreError
from ...security.trial_access import reserve_or_charge_generation
from ...services import generation_admission, generation_recovery
from ...services.polza_image_quote import NANO_BANANA_ID, ImageQuote, quote_image
from ...services.polza_nano25_worker_policy import _principal, _session_digest, bind_owner_admission

NANO25_OWNER_PATH = "/api/admin/polza/nano25-owner/generate"
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_JOB = re.compile(r"job_[0-9]{8}_[0-9]{6}_[0-9a-f]{6,32}\Z")
_DENIED = "POLZA_NANO25_ACTIVATION_DENIED"
_STALE = "POLZA_NANO25_PRICE_CHANGED"
_MAX_LIFE = timedelta(minutes=5)


@dataclass(frozen=True)
class Nano25OperatorActivation:
    """Server-issued once; never populate from HTTP request fields."""
    job_id: str
    owner: str
    session_hash: str
    prompt: str
    quote_hash: str
    cap_rub: Decimal
    expires_at: datetime


@dataclass(frozen=True)
class Nano25IngressDeps:
    require_trusted_admin: Callable[[Request], Mapping[str, Any]]
    connect: Callable[[], sqlite3.Connection]
    request_factory: Callable[..., Any]
    charge_generation_tokens: Callable[..., Mapping[str, Any]]
    persist_job: Callable[..., None]
    require_available: Callable[[Decimal], Awaitable[None]]
    publish_job: Callable[[dict], Awaitable[None]]
    record_audit: Callable[..., None]
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)


def issue_nano25_job_id() -> str:
    """Server-side identifier for trusted operator preparation; no authorization implied."""
    return "job_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex


def _expected(a, now):
    if (type(a) is not Nano25OperatorActivation or not isinstance(a.expires_at, datetime)
            or a.expires_at.utcoffset() != timedelta(0) or now.utcoffset() != timedelta(0)
            or not now < a.expires_at <= now + _MAX_LIFE or not _JOB.fullmatch(a.job_id)
            or not a.owner or not _HEX.fullmatch(a.session_hash) or not _HEX.fullmatch(a.quote_hash)
            or type(a.cap_rub) is not Decimal or not a.cap_rub.is_finite() or not 0 < a.cap_rub <= 10
            or a.cap_rub.as_tuple().exponent < -2):
        raise HTTPException(403, _DENIED)


def _scope(trusted, a):
    owner, user_id, session = (trusted.get(k) for k in ("internal_user_id", "legacy_user_id", "session_id"))
    if (owner != a.owner or not isinstance(user_id, str) or not user_id or user_id == "demo_user"
            or not isinstance(session, str) or not 1 <= len(session) <= 128
            or not hmac.compare_digest(_session_digest(session), a.session_hash)):
        raise HTTPException(403, _DENIED)
    return user_id


def _quote(conn, user_id, a, now) -> ImageQuote:
    row = conn.execute("SELECT plan FROM users WHERE id=? AND internal_user_id=? AND role='admin' AND banned=0",
                       (user_id, a.owner)).fetchone()
    if not row:
        raise HTTPException(403, _DENIED)
    try:
        quote = replace(quote_image(conn, plan=str(row[0] or "").lower(), now=now, model_id=NANO_BANANA_ID),
                        account_scope=user_id)
    except (ValueError, ArithmeticError) as exc:
        raise HTTPException(409, _STALE) from exc
    if quote.supplier_rub != a.cap_rub or not hmac.compare_digest(quote.fingerprint, a.quote_hash):
        raise HTTPException(409, _STALE)
    return quote


def _admit(deps, a, trusted, user_id, req, normalized, request):
    runtime_job = None

    def create(conn):
        nonlocal runtime_job
        now = deps.clock()
        _expected(a, now)
        quote = _quote(conn, user_id, a, now)
        if conn.execute("SELECT 1 FROM jobs WHERE id=?", (a.job_id,)).fetchone():
            raise HTTPException(409, _DENIED)
        pending = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE provider='polza' AND status IN ('queued','running','uploading')",
        ).fetchone()[0]
        if pending >= generation_recovery.POLZA_IMAGE_QUEUE_LIMIT:
            raise HTTPException(429, "IMAGE_GENERATION_QUEUE_FULL")
        job = {"id": a.job_id, "userId": user_id, "mode": req.mode, "provider": req.provider,
               "status": "queued", "progress": 0, "message": "В очереди", "request": req.model_dump(),
               "tokenCost": quote.tokens, "createdAt": now.isoformat()}
        charge = reserve_or_charge_generation(
            conn, a.owner, a.job_id, now=now.isoformat(), job=job,
            charge=lambda: deps.charge_generation_tokens(conn, user_id, quote.tokens, a.job_id, req,
                                                          quote.ledger_snapshot()),
            denied=lambda detail: HTTPException(403, detail=detail),
        )
        if charge["daily_part"] != 0 or charge["balance_part"] != quote.tokens:
            raise HTTPException(403, "PAID_BALANCE_REQUIRED")
        # Reconciliation inside the existing charge path can change the owner tariff.
        if _quote(conn, user_id, a, deps.clock()) != quote:
            raise HTTPException(409, _STALE)
        deps.persist_job(job, req, conn=conn)
        runtime_job = job
        return a.job_id, {"id": a.job_id, "status": "queued"}

    idempotency_key = "nano25-owner-v1:" + a.job_id
    with closing(deps.connect()) as conn, conn:
        result = generation_admission.admit_generation(
            conn, trusted_user_id=user_id, idempotency_key=idempotency_key,
            normalized_request=normalized, create_job_and_accounting=create,
        )
        if result.job_id != a.job_id:
            raise HTTPException(409, _DENIED)
        if result.created:
            now = deps.clock()
            _expected(a, now)
            bind_owner_admission(conn, trusted_admin=trusted, job_id=a.job_id, user_id=user_id,
                                 prompt=req.prompt, now=now, expires_at=a.expires_at)
            deps.record_audit(
                conn, "admin_polza_nano25_owner_admit", actor_internal_user_id=a.owner,
                entity_type="generation_job", entity_id=a.job_id, request=request,
                after={"model": NANO_BANANA_ID, "supplierCapRub": format(a.cap_rub, "f"), "quote": a.quote_hash},
            )
        return result, runtime_job


async def require_nano25_ready(state, key, cap: Decimal) -> None:
    """Strict private sidecar readiness plus existing read-only same-key funds."""
    async def current_key():
        return await asyncio.to_thread(key)

    try:
        configured = await current_key()
        if not await PolzaNano25PrivateTransport(api_key=configured, quote_rub=cap).ready():
            raise HTTPException(503, "IMAGE_GENERATION_UNAVAILABLE")
        health = for_application(state)
        await asyncio.wait_for(health.refresh(current_key, check_polza_key), timeout=2)
        if not health.allows_new(configured, cap):
            raise HTTPException(503, "POLZA_IMAGE_FUNDS_UNVERIFIED")
    except (PolzaTransportError, SecretStoreError, TimeoutError, ValueError):
        raise HTTPException(503, "IMAGE_GENERATION_UNAVAILABLE") from None


def build_nano25_private_ingress(
    deps: Nano25IngressDeps, activation: Nano25OperatorActivation | None,
) -> Callable[[Request], Awaitable[JSONResponse]]:
    """The composition shell may register this route only with an explicit activation."""

    async def nano25_owner_generate(request: Request) -> JSONResponse:
        trusted = deps.require_trusted_admin(request)
        now = deps.clock()
        _expected(activation, now)
        a = activation
        user_id = _scope(trusted, a)
        if (request.headers.getlist("x-izo-nano25-action") != ["run"]
                or request.headers.get("transfer-encoding") is not None or request.url.query
                or request.headers.get("content-length") not in (None, "0")):
            raise HTTPException(400, _DENIED)
        async for part in request.stream():
            if part:
                raise HTTPException(400, _DENIED)
        try:
            validate_image_prompt(a.prompt)
            a.prompt.encode("utf-8", "strict")
        except (ValueError, UnicodeError) as exc:
            raise HTTPException(403, _DENIED) from exc
        if a.prompt != a.prompt.strip():
            raise HTTPException(403, _DENIED)
        req = deps.request_factory(provider="polza", mode="text_to_image", modelProfile=NANO_BANANA_ID,
                                   prompt=a.prompt, width=1024, height=1024)
        normalized = {"request": req.model_dump(mode="json"), "job": a.job_id,
                      "quote": a.quote_hash, "session": a.session_hash, "expires": a.expires_at.isoformat()}
        try:
            # Cheapest fail-closed checks precede relay readiness; no network occurs in the write transaction.
            with closing(deps.connect()) as conn:
                receipt = generation_admission.lookup_generation_admission(
                    conn, trusted_user_id=user_id, idempotency_key="nano25-owner-v1:" + a.job_id,
                    normalized_request=normalized,
                )
                if receipt is not None:
                    if receipt.job_id != a.job_id:
                        raise HTTPException(409, _DENIED)
                    return JSONResponse(receipt.response, status_code=200, headers={"Cache-Control": "no-store"})
                _principal(conn, user_id, a.job_id)
                _quote(conn, user_id, a, deps.clock())
            await deps.require_available(a.cap_rub)
            result, runtime_job = await asyncio.to_thread(_admit, deps, a, trusted, user_id, req, normalized, request)
        except (PermissionError, generation_admission.IdempotencyConflict):
            raise HTTPException(409, _DENIED) from None
        except sqlite3.OperationalError:
            raise HTTPException(503, "POLZA_NANO25_STORAGE_UNAVAILABLE") from None
        if result.created:
            # Notification is post-commit; durable recovery retains the exact admitted job if interrupted.
            await deps.publish_job(runtime_job)
        return JSONResponse(result.response, status_code=201 if result.created else 200,
                            headers={"Cache-Control": "no-store"})

    return nano25_owner_generate
