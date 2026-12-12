"""Narrow Polza video offer/admission API; runtime policy is injected."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ...integrations.polza_balance import check_polza_key
from ...integrations.polza_health import for_application
from ...security.secret_store import SecretStoreError
from ...services.polza_video_studio import MODEL, Request as VideoIntent, Studio, VideoStudioError


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid",strict=True)
    model: Literal["polza:grok-imagine-video-1-5"]
    mode: Literal["text_to_video"]
    duration: int = Field(strict=True,ge=1,le=1)
    resolution: Literal["480p"]
    aspectRatio: Literal["16:9"]
    generateAudio: StrictBool
    prompt: str = Field(min_length=1,max_length=1200)


def create_polza_video_router(
    studio: Studio, require_user: Callable, verify_social: Callable, *,
    balance_key: Callable[[], str],
    balance_probe: Callable[[str], Awaitable[dict]] = check_polza_key,
) -> APIRouter:
    router = APIRouter(prefix="/api/video/polza")
    cache_headers = {"Cache-Control":"no-store"}

    def read_balance_key() -> str:
        try:
            return balance_key() or ""
        except SecretStoreError:
            return ""

    async def current_key() -> str:
        return await asyncio.to_thread(read_balance_key)

    async def refresh_health(request: Request) -> None:
        health = for_application(request.app.state)
        try:
            await asyncio.wait_for(health.refresh(current_key, balance_probe), 2)
        except asyncio.TimeoutError:
            pass  # The bounded shared probe continues; current health fails closed.

    def funds_guard(request: Request) -> Callable[[Decimal], bool]:
        def permits(amount: Decimal) -> bool:
            # All asynchronous refresh/state creation is owned by the app loop.
            health = getattr(request.app.state, "izo_polza_provider_health", None)
            return health is not None and health.allows_new(read_balance_key(), amount)
        return permits

    @router.get("/offer")
    async def offer(request: Request) -> JSONResponse:
        trusted = await asyncio.to_thread(require_user, request)
        user_id = trusted["legacy_user_id"]
        try:
            # This first call is DB-only and produces no client response.
            # A global/policy/tier rejection must not trigger a provider check.
            await asyncio.to_thread(studio.offer, user_id)
            await refresh_health(request)
            saved = await asyncio.to_thread(studio.offer, user_id, check_funds=funds_guard(request))
            return JSONResponse(saved,headers=cache_headers)
        except VideoStudioError as exc:
            raise HTTPException(exc.status,exc.code,headers=cache_headers) from None

    @router.post("/generate")
    async def generate(body: Body, request: Request) -> JSONResponse:
        trusted = await asyncio.to_thread(require_user, request)
        # Keep the client-facing purchase rejection explicit for a definitive
        # pre-admission invalid request. Unknown server failures are not releases.
        if body.model != MODEL or type(body.duration) is not int or body.generateAudio is not False:
            raise HTTPException(422,"POLZA_VIDEO_INVALID_REQUEST",headers=cache_headers)
        try:
            purchase = dict(key=request.headers.get("Idempotency-Key",""),
                            quote_id=request.headers.get("X-IZO-Video-Quote",""),
                            check_new=lambda: verify_social(trusted))
            user_id, intent = trusted["legacy_user_id"], VideoIntent(body.prompt)
            existing = await asyncio.to_thread(studio.preflight, user_id, intent, **purchase)
            if existing is not None:
                return JSONResponse(existing,headers=cache_headers)
            await refresh_health(request)
            result = await asyncio.to_thread(studio.submit, user_id, intent,
                                             check_funds=funds_guard(request), **purchase)
            return JSONResponse(result,headers=cache_headers)
        except VideoStudioError as exc:
            raise HTTPException(exc.status,exc.code,headers=cache_headers) from None

    return router
