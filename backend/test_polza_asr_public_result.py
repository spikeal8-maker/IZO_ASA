"""Synthetic bounded public ASR result contract; no network, no real key, no spend."""
from __future__ import annotations

import asyncio
from decimal import Decimal
from io import BytesIO
import wave

import httpx
import pytest

from app.integrations import polza_asr as asr
from app.integrations.polza import PolzaTransportError


def recording(*, seconds=1, rate=8000):
    output = BytesIO()
    with wave.open(output, "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        w.writeframes(b"\0\0" * int(rate * seconds))
    return output.getvalue()


def invoke(handler, *, function=asr.request_polza_asr, **kwargs):
    params = dict(audio=recording(), language="ru", model="ai-sage/gigaam-v3",
                  api_key="pza_synthetic_only", transport=httpx.MockTransport(handler))
    params.update(kwargs)
    return asyncio.run(function(**params))


def test_public_result_keeps_full_transcript_admin_preview_stays_trimmed():
    text = "dictation " * 300 + "SENTINEL-TAIL-42"
    pinned = "https://polza.ai/api/v1/audio/transcriptions"
    seen = []

    def handler(req):
        seen.append(str(req.url))
        assert str(req.url) == pinned
        return httpx.Response(200, json={"text": f"  {text}  "})

    public = invoke(handler, function=asr.request_polza_asr_public_result)
    assert public.transcript == text
    assert len(public.transcript) > 2000
    assert public.transcript.endswith("SENTINEL-TAIL-42")
    assert public.cost_rub is None

    preview = invoke(handler)
    assert preview == text[:2000]
    assert "SENTINEL-TAIL-42" not in preview
    assert seen == [pinned, pinned]


@pytest.mark.parametrize(("content", "expected"), [
    (b'{"text": "ok", "usage": {"cost_rub": 2.5}}', Decimal("2.5")),
    (b'{"text": "ok", "usage": {"cost_rub": 0}}', Decimal(0)),
    (b'{"text": "ok", "usage": {"cost_rub": 1}}', Decimal(1)),
    (b'{"text": "ok", "usage": {"cost_rub": "1.5"}}', None),
    (b'{"text": "ok", "usage": {"cost_rub": "unknown"}}', None),
    (b'{"text": "ok", "usage": {"cost_rub": true}}', None),
    (b'{"text": "ok", "usage": {"cost_rub": false}}', None),
    (b'{"text": "ok", "usage": {"cost_rub": -0.01}}', None),
    (b'{"text": "ok", "usage": {"cost_rub": NaN}}', None),
    (b'{"text": "ok", "usage": {"cost_rub": Infinity}}', None),
    (b'{"text": "ok", "usage": {"cost": 3}}', None),
    (b'{"text": "ok", "usage": {"prompt_tokens": 10, "completion_tokens": 5}}', None),
    (b'{"text": "ok", "usage": null}', None),
    (b'{"text": "ok"}', None),
], ids=["float", "zero-int", "int", "numeric-string", "string-placeholder", "bool-true",
        "bool-false", "negative", "nan", "infinity", "alias-only", "tokens-no-estimate",
        "usage-null", "usage-absent"])
def test_actual_cost_only_from_provider_cost_rub(content, expected):
    result = invoke(lambda _: httpx.Response(200, content=content),
                    function=asr.request_polza_asr_public_result)
    assert result.transcript == "ok"
    assert result.cost_rub == expected


def test_public_result_shares_the_same_rejections():
    def never(_):
        pytest.fail("A rejected request reached the transport")

    with pytest.raises(PolzaTransportError, match="POLZA_ASR_KEY_UNAVAILABLE"):
        invoke(never, api_key="short", function=asr.request_polza_asr_public_result)
    with pytest.raises(PolzaTransportError, match="POLZA_ASR_MODEL_OR_LANGUAGE_INVALID"):
        invoke(never, model="unlisted", function=asr.request_polza_asr_public_result)
    with pytest.raises(PolzaTransportError, match="POLZA_ASR_NO_TRANSCRIPT"):
        invoke(lambda _: httpx.Response(200, json={"text": "  "}),
               function=asr.request_polza_asr_public_result)
    with pytest.raises(PolzaTransportError, match="POLZA_ASR_RESPONSE_TOO_LARGE"):
        invoke(lambda _: httpx.Response(200, content=b"z" * (asr.MAX_TRANSCRIPT_RESPONSE + 1)),
               function=asr.request_polza_asr_public_result)
