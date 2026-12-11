"""Narrow Polza video offer/admission API; runtime policy is injected."""
from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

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


def create_polza_video_router(studio: Studio, require_user: Callable, verify_social: Callable) -> APIRouter:
    router = APIRouter(prefix="/api/video/polza")
    cache_headers = {"Cache-Control":"no-store"}

    @router.get("/offer")
    def offer(request: Request) -> JSONResponse:
        trusted = require_user(request)
        try:
            return JSONResponse(studio.offer(trusted["legacy_user_id"]),headers=cache_headers)
        except VideoStudioError as exc:
            raise HTTPException(exc.status,exc.code,headers=cache_headers) from None

    @router.post("/generate")
    def generate(body: Body, request: Request) -> JSONResponse:
        trusted = require_user(request)
        # Keep the client-facing purchase rejection explicit for a definitive
        # pre-admission invalid request. Unknown server failures are not releases.
        if body.model != MODEL or type(body.duration) is not int or body.generateAudio is not False:
            raise HTTPException(422,"POLZA_VIDEO_INVALID_REQUEST",headers=cache_headers)
        try:
            result = studio.submit(trusted["legacy_user_id"],VideoIntent(body.prompt),
                                   key=request.headers.get("Idempotency-Key",""),
                                   quote_id=request.headers.get("X-IZO-Video-Quote",""),
                                   check_new=lambda: verify_social(trusted))
            return JSONResponse(result,headers=cache_headers)
        except VideoStudioError as exc:
            raise HTTPException(exc.status,exc.code,headers=cache_headers) from None

    return router
