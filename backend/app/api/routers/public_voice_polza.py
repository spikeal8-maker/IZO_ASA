"""Public Polza voice dictation routes behind one trusted-user router factory.

POLZA-PUBLIC-ASR-BACKEND-RELEASE-001: the whole public voice surface lives in
this APIRouter factory so backend/main.py keeps its frozen composition shell.
Every capability is injected (db connect, trusted-user resolver, config,
secret getter, readiness probe, transport, result adapter); the only provider
send is the exact bounded ``request_polza_asr_public_result`` adapter. Default
state stays disabled: nothing is enabled without an explicit True opt-in, the
v10 consent ledger and local readiness.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, Request, UploadFile

from ...database.migrations import PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION
from ...integrations.polza_asr import (
    configured_polza_asr_transport,
    request_polza_asr_public_result,
)
from ...services.admin_voice_probe import polza_voice_preview_status
from ...services.public_voice_audio import (
    PublicVoiceAudioError,
    normalize_browser_audio,
)
from ...services.public_voice_consent_store import PublicVoiceConsentStore
from ...services.public_voice_dispatch import (
    OUTCOME_TRANSCRIPT,
    OUTCOME_UNKNOWN,
    DispatchRequest,
    PublicVoiceDispatch,
)

CONSENT_HEADER = "X-IZO-Voice-Consent"
_MAX_UPLOAD_BYTES = 8 * 1024 * 1024
_MAX_DURATION_MS = 120_000
_CONTENT_TYPES = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a",
                  "audio/wav": "wav", "audio/x-wav": "wav"}
_CONFIRM_ERRORS = {"unknown", "binding_mismatch", "invalid_challenge", "expired"}


@dataclass(frozen=True)
class PublicVoicePolzaDependencies:
    """All seams the router needs; composition stays in backend/main.py."""

    connect_db: Callable[[], sqlite3.Connection]
    require_trusted_user: Callable[[Request], dict[str, Any]]
    assistant_models_config: Callable[[], dict[str, Any]]
    read_secret: Callable[[str], str]
    voice_preview_status: Callable[[Callable[[str], str]], dict[str, Any]] = (
        polza_voice_preview_status
    )
    transport_factory: Callable[[], Any] = configured_polza_asr_transport


def _public_voice_enabled(deps: PublicVoicePolzaDependencies) -> bool:
    voice = deps.assistant_models_config()["voice"]
    return voice.get("polzaPublicEnabled") is True and bool(voice.get("transcriptionPublished", True))


def _canonicalize_audio(audio: bytes, content_type: str, filename: str) -> bytes:
    if len(audio) > _MAX_UPLOAD_BYTES:
        raise HTTPException(413, "INPUT_TOO_LARGE")
    fmt = (_CONTENT_TYPES.get(content_type.lower().split(";")[0])
           or Path(filename).suffix.lower().lstrip("."))
    try:
        return normalize_browser_audio(audio, fmt)
    except PublicVoiceAudioError as exc:
        raise HTTPException(415 if exc.code == "FORMAT_UNSUPPORTED" else 400, exc.code) from exc


def _build_dispatch(deps: PublicVoicePolzaDependencies) -> PublicVoiceDispatch:
    async def adapter(**kwargs: Any) -> Any:
        key = await asyncio.to_thread(deps.read_secret, "polza_api_key")
        return await request_polza_asr_public_result(
            api_key=key, transport=deps.transport_factory(), **kwargs)

    return PublicVoiceDispatch(
        store=PublicVoiceConsentStore(deps.connect_db), adapter=adapter, admin_opt_in=True)


async def _polza_voice_intent(
    deps: PublicVoicePolzaDependencies,
    request: Request,
    file: UploadFile,
    model: str,
    language: str,
    duration_ms: int,
    *,
    confirmed: bool,
) -> DispatchRequest:
    trusted = deps.require_trusted_user(request)
    if "consent_id" in request.query_params:
        raise HTTPException(400, "POLZA_PUBLIC_ASR_DISALLOWED_TOKEN")
    if not _public_voice_enabled(deps):
        raise HTTPException(403, "POLZA_PUBLIC_ASR_DISABLED")
    token = request.headers.get(CONSENT_HEADER)
    if bool(token) != confirmed or (confirmed and not token.strip()):
        raise HTTPException(400, "POLZA_PUBLIC_ASR_CONFIRM_UPLOAD")
    if duration_ms > _MAX_DURATION_MS:
        raise HTTPException(400, "DURATION_EXCEEDED")
    raw = await file.read(_MAX_UPLOAD_BYTES + 1)
    if not raw:
        raise HTTPException(400, "INVALID_AUDIO")
    wav = await asyncio.to_thread(
        _canonicalize_audio, raw, file.content_type or "", file.filename or "")
    return DispatchRequest(trusted["internal_user_id"], trusted["session_id"],
                           model, language, wav, token)


def create_public_voice_polza_router(deps: PublicVoicePolzaDependencies) -> APIRouter:
    router = APIRouter(prefix="/api/tools/transcribe/polza", tags=["public-voice-polza"])

    @router.get("/options")
    async def polza_voice_options(request: Request) -> dict[str, Any]:
        deps.require_trusted_user(request)
        with closing(deps.connect_db()) as conn:
            has_schema = conn.execute("PRAGMA user_version").fetchone()[0] == PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION.version
        if not has_schema or not _public_voice_enabled(deps):
            return {"enabled": False, "models": []}
        ready = await asyncio.to_thread(deps.voice_preview_status, deps.read_secret)
        return {"enabled": ready["ready"] is True, "models": ready["models"] if ready["ready"] else []}

    @router.post("/challenge")
    async def transcribe_polza_challenge(
        request: Request,
        file: UploadFile = File(...),
        model: str = "",
        language: str = "ru",
        duration_ms: int = 0,
    ) -> dict[str, Any]:
        intent = await _polza_voice_intent(deps, request, file, model, language, duration_ms, confirmed=False)
        try:
            return {"consentId": await asyncio.to_thread(_build_dispatch(deps).issue_confirmation, intent)}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except (RuntimeError, sqlite3.Error) as exc:
            raise HTTPException(503, "POLZA_PUBLIC_ASR_UNAVAILABLE") from exc

    @router.post("")
    async def transcribe_polza(
        request: Request,
        file: UploadFile = File(...),
        model: str = "",
        language: str = "ru",
        duration_ms: int = 0,
    ) -> dict[str, Any]:
        intent = await _polza_voice_intent(deps, request, file, model, language, duration_ms, confirmed=True)
        try:
            result = await _build_dispatch(deps).dispatch(intent)
        except (RuntimeError, sqlite3.Error) as exc:
            raise HTTPException(503, "POLZA_PUBLIC_ASR_UNAVAILABLE") from exc
        if result.outcome == OUTCOME_TRANSCRIPT:
            return {"status": "transcript", "text": result.transcript,
                    "costRub": str(result.cost_rub) if result.cost_rub is not None else None}
        if result.outcome == OUTCOME_UNKNOWN:
            return {"status": "unknown", "text": None, "costRub": None}
        if result.reason in _CONFIRM_ERRORS:
            raise HTTPException(400, "POLZA_PUBLIC_ASR_CONFIRM_UPLOAD")
        raise HTTPException(400, f"POLZA_PUBLIC_ASR_{result.reason.upper()}")

    return router
