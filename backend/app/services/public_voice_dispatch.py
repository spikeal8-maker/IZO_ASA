"""Consent-to-dispatch assembly for public voice dictation.

POLZA-PUBLIC-ASR-DISPATCH-001: one confirmed recording is sent exactly once
through the durable claim, and only the winning sender reaches the injected
fixed ASR result adapter. The bounded transcript is returned to the editable
draft caller only; nothing becomes a chat message, there is no fallback, no
automatic retry and no fresh challenge on replay. Ambiguous provider outcomes
stay unknown and never turn into success or zero cost.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal

from ..integrations.polza_asr import MAX_AUDIO_BYTES, POLZA_ASR_MODELS, PolzaAsrPublicResult
from .public_voice_consent_store import (
    STATE_CLAIMED, STATE_UNKNOWN,
    ConsentBinding,
    PublicVoiceConsentStore,
    upload_digest,
)

OUTCOME_TRANSCRIPT = "transcript"
OUTCOME_REJECTED = "rejected"
OUTCOME_UNKNOWN = "unknown"
_LANGUAGES = ("ru", "en")


@dataclass(frozen=True)
class DispatchRequest:
    """One dispatch intent; identity comes from the trusted server session, never the client."""

    owner_user_id: str
    session_id: str
    model: str
    language: str
    audio: bytes  # already normalized canonical WAV bytes; this service does not re-normalize
    confirmation: str | None = None


@dataclass(frozen=True)
class DispatchResult:
    """Bounded result for the draft caller; no chat delivery and no diagnostics leak."""

    outcome: str
    reason: str
    transcript: str | None = None
    cost_rub: Decimal | None = None


class PublicVoiceDispatch:
    """Assembles challenge -> durable claim -> one bounded provider send."""

    def __init__(self, *, store: PublicVoiceConsentStore,
                 adapter: Callable[..., Awaitable[PolzaAsrPublicResult]],
                 admin_opt_in: bool = False) -> None:
        if not callable(adapter):
            raise ValueError("DISPATCH_ADAPTER_REQUIRED")
        self._store = store
        self._adapter = adapter
        self._admin_opt_in = admin_opt_in is True

    def issue_confirmation(self, request: DispatchRequest) -> str:
        """Explicit bounded opaque challenge; never sends and never re-issues on replay."""
        if not self._admin_opt_in:
            raise ValueError("DISPATCH_OPT_IN_REQUIRED")
        problem = self._reject_reason(request)
        if problem:
            raise ValueError(problem)
        if request.confirmation is not None:
            raise ValueError("DISPATCH_CHALLENGE_REISSUE_DENIED")
        return self._store.issue(self._binding(request))

    async def dispatch(self, request: DispatchRequest) -> DispatchResult:
        """Send at most once per durable claim; a lost or ambiguous claim never sends."""
        if not self._admin_opt_in:
            return DispatchResult(OUTCOME_REJECTED, "admin_opt_in_required")
        problem = self._reject_reason(request)
        if problem:
            return DispatchResult(OUTCOME_REJECTED, problem)
        token = request.confirmation
        if not isinstance(token, str) or not token.strip():
            # A replay or a missing supplied token only denies; no fresh challenge is generated.
            return DispatchResult(OUTCOME_REJECTED, "confirmation_required")
        # The blocking SQLite write commits before the provider may run.
        claim = await asyncio.to_thread(self._store.claim, token, self._binding(request))
        if not claim.won:
            if claim.state in (STATE_CLAIMED, STATE_UNKNOWN):
                return DispatchResult(OUTCOME_UNKNOWN, "provider_ambiguous")
            return DispatchResult(OUTCOME_REJECTED, claim.reason)
        try:
            result = await self._adapter(audio=request.audio, model=request.model, language=request.language)
            if not isinstance(result, PolzaAsrPublicResult):
                raise TypeError("DISPATCH_ADAPTER_RESULT_INVALID")
        except asyncio.CancelledError:
            self._settle(token, self._store.mark_unknown)
            raise
        except Exception:
            # Transport failure, timeout or possible receipt: conservatively unknown.
            self._settle(token, self._store.mark_unknown)
            return DispatchResult(OUTCOME_UNKNOWN, "provider_ambiguous")
        self._settle(token, self._store.complete)
        return DispatchResult(OUTCOME_TRANSCRIPT, "transcript", result.transcript, result.cost_rub)

    @staticmethod
    def _settle(token: str, settle: Callable[[str], object]) -> None:
        try:
            settle(token)
        except Exception:
            # A failing result store must not erase the claim; it still blocks every replay.
            pass

    @staticmethod
    def _binding(request: DispatchRequest) -> ConsentBinding:
        return ConsentBinding(owner_user_id=request.owner_user_id, session_id=request.session_id,
                              audio_digest=upload_digest(request.audio), model=request.model,
                              language=request.language)

    @staticmethod
    def _reject_reason(request: DispatchRequest) -> str | None:
        for name in ("owner_user_id", "session_id"):
            value = getattr(request, name)
            if not isinstance(value, str) or not value.strip():
                return "auth_context_required"
        if request.model not in POLZA_ASR_MODELS:
            return "model_not_allowlisted"
        if request.language not in _LANGUAGES:
            return "language_not_allowlisted"
        audio = request.audio
        if not isinstance(audio, bytes) or not 0 < len(audio) <= MAX_AUDIO_BYTES:
            return "audio_invalid"
        return None
