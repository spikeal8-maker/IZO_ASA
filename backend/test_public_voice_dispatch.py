"""Synthetic dispatch assembly evidence: fake transport only, no network, no real key, no spend.

POLZA-PUBLIC-ASR-DISPATCH-001. Every case runs on a temporary SQLite file with
independent connections; the restart case replays the original confirmation
after the first service instance is gone, proving exactly one outbound attempt.
"""

from __future__ import annotations

import asyncio
import sqlite3
from decimal import Decimal
from functools import partial
from io import BytesIO
import wave

import httpx
import pytest

from app.integrations.polza_asr import PolzaAsrPublicResult, request_polza_asr_public_result
from app.services import public_voice_consent_store as store
from app.services.public_voice_dispatch import (
    OUTCOME_REJECTED,
    OUTCOME_TRANSCRIPT,
    OUTCOME_UNKNOWN,
    DispatchRequest,
    PublicVoiceDispatch,
)

TEXT = "dictation " * 300 + "SENTINEL-TAIL-42"


def canonical_wav(seconds=1, rate=8000):
    out = BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        w.writeframes(b"\0\0" * int(rate * seconds))
    return out.getvalue()


AUDIO = canonical_wav()


def intent(**overrides):
    base = dict(owner_user_id="user-1", session_id="session-1", model="ai-sage/gigaam-v3",
                language="ru", audio=AUDIO)
    return DispatchRequest(**{**base, **overrides})


class Harness:
    """One database file; every service() opens independent SQLite connections."""

    def __init__(self, tmp_path):
        self.path = tmp_path / "dispatch.sqlite3"
        seed = sqlite3.connect(str(self.path))
        try:
            assert store.initialize_schema(seed) is True
        finally:
            seed.close()

    def service(self, adapter, *, admin_opt_in=True):
        return PublicVoiceDispatch(
            store=store.PublicVoiceConsentStore(
                lambda: sqlite3.connect(str(self.path), timeout=30)),
            adapter=adapter, admin_opt_in=admin_opt_in)

    def states(self):
        conn = sqlite3.connect(str(self.path))
        try:
            return [row[0] for row in conn.execute(
                "SELECT state FROM public_voice_attempt_claims ORDER BY rowid")]
        finally:
            conn.close()


def transport_adapter(handler):
    return partial(request_polza_asr_public_result, api_key="pza_synthetic_only",
                   transport=httpx.MockTransport(handler), timeout_seconds=5)


def test_dropped_reply_after_full_upload_sends_once_across_restart(tmp_path):
    harness = Harness(tmp_path)
    attempts = []

    def handler(req):
        attempts.append(req.read())  # the entire ordinary upload is consumed before the drop
        raise httpx.ReadError("synthetic dropped reply")

    service = harness.service(transport_adapter(handler))
    token = service.issue_confirmation(intent())
    first = asyncio.run(service.dispatch(intent(confirmation=token)))
    assert first.outcome == OUTCOME_UNKNOWN and first.reason == "provider_ambiguous"
    assert first.transcript is None and first.cost_rub is None
    assert len(attempts) == 1 and b"recording.wav" in attempts[0]

    restarted = harness.service(transport_adapter(handler))  # same file, independent connections
    replay = asyncio.run(restarted.dispatch(intent(confirmation=token)))
    assert replay.outcome == OUTCOME_UNKNOWN and replay.cost_rub is None
    assert len(attempts) == 1, "no second outbound attempt or fallback after restart"
    assert harness.states() == [store.STATE_UNKNOWN]


@pytest.mark.parametrize(("payload", "expected"), [
    ({"text": f"  {TEXT}  ", "usage": {"cost_rub": 2.5}}, Decimal("2.5")),
    ({"text": f"  {TEXT}  "}, None),
], ids=["actual-cost", "cost-not-returned"])
def test_success_returns_full_transcript_and_preserves_typed_cost(tmp_path, payload, expected):
    harness = Harness(tmp_path)
    service = harness.service(transport_adapter(lambda req: httpx.Response(200, json=payload)))
    token = service.issue_confirmation(intent())
    result = asyncio.run(service.dispatch(intent(confirmation=token)))
    assert result.outcome == OUTCOME_TRANSCRIPT
    assert result.transcript == TEXT and len(result.transcript) > 2000
    assert result.transcript.endswith("SENTINEL-TAIL-42")
    assert result.cost_rub == expected
    assert harness.states() == [store.STATE_COMPLETED]


def test_unconfirmed_missing_auth_and_opt_out_never_reach_provider(tmp_path):
    harness = Harness(tmp_path)
    calls = []

    async def adapter(**kwargs):
        calls.append(kwargs)
        return PolzaAsrPublicResult(transcript="never", cost_rub=None)

    service = harness.service(adapter)
    token = service.issue_confirmation(intent())
    denied = [
        asyncio.run(service.dispatch(intent(confirmation=""))),
        asyncio.run(service.dispatch(intent(confirmation="pvc_unknown_token"))),
        asyncio.run(service.dispatch(intent(confirmation=token, owner_user_id=""))),
        asyncio.run(harness.service(adapter, admin_opt_in=False).dispatch(intent(confirmation=token))),
    ]
    assert [item.outcome for item in denied] == [OUTCOME_REJECTED] * 4
    assert [item.reason for item in denied] == [
        "confirmation_required", "unknown", "auth_context_required", "admin_opt_in_required"]
    assert calls == []
    assert harness.states() == [store.STATE_PENDING], "no fresh challenge issued on replay/missing token"


def test_cancellation_marks_unknown_and_blocks_replay(tmp_path):
    harness = Harness(tmp_path)
    calls = []

    async def adapter(**kwargs):
        calls.append(kwargs)
        raise asyncio.CancelledError

    service = harness.service(adapter)
    token = service.issue_confirmation(intent())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(service.dispatch(intent(confirmation=token)))
    assert len(calls) == 1
    assert harness.states() == [store.STATE_UNKNOWN]
    replay = asyncio.run(service.dispatch(intent(confirmation=token)))
    assert replay.outcome == OUTCOME_UNKNOWN and replay.cost_rub is None and len(calls) == 1


def test_result_storage_failure_keeps_the_original_claim(tmp_path):
    harness = Harness(tmp_path)

    class UnwritableStore:
        def issue(self, binding):
            return harness_store.issue(binding)

        def claim(self, token, binding):
            return harness_store.claim(token, binding)

        def complete(self, token):
            raise sqlite3.OperationalError("synthetic storage failure")

        mark_unknown = complete

    harness_store = store.PublicVoiceConsentStore(
        lambda: sqlite3.connect(str(harness.path), timeout=30))
    service = PublicVoiceDispatch(store=UnwritableStore(), adapter=transport_adapter(
        lambda req: httpx.Response(200, json={"text": "ok"})), admin_opt_in=True)
    token = service.issue_confirmation(intent())
    result = asyncio.run(service.dispatch(intent(confirmation=token)))
    assert result.outcome == OUTCOME_TRANSCRIPT and result.transcript == "ok"
    assert harness.states() == [store.STATE_CLAIMED], "claim survives a failing result store"
    replay = asyncio.run(service.dispatch(intent(confirmation=token)))
    assert replay.outcome == OUTCOME_UNKNOWN and replay.cost_rub is None
