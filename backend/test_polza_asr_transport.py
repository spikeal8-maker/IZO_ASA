from __future__ import annotations

import asyncio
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


def invoke(handler, **kwargs):
    params = dict(audio=recording(), language="ru", model="ai-sage/gigaam-v3",
                  api_key="pza_synthetic_only", transport=httpx.MockTransport(handler))
    params.update(kwargs)
    return asyncio.run(asr.request_polza_asr(**params))


def test_fixed_multipart_transcription():
    seen = []
    def handler(req):
        seen.append(req)
        assert req.method == "POST"
        assert str(req.url) == "https://polza.ai/api/v1/audio/transcriptions"
        assert req.headers["authorization"] == "Bearer pza_synthetic_only"
        assert req.headers["accept-encoding"] == "identity"
        assert req.headers["content-type"].startswith("multipart/form-data;")
        assert b'name="model"' in req.content and b'ai-sage/gigaam-v3' in req.content
        assert b'name="language"\r\n\r\nru' in req.content
        assert b'name="file"; filename="recording.wav"' in req.content
        assert recording() in req.content
        assert b"private-audio-metadata-marker" not in req.content
        return httpx.Response(200, json={"text": "  synthetic transcript  ", "usage": {"cost": 0}})
    assert invoke(handler, audio=recording() + b"private-audio-metadata-marker") == "synthetic transcript"
    assert len(seen) == 1


@pytest.mark.parametrize(("kwargs", "error"), [
    ({"audio": b"not wav"}, "AUDIO_INVALID"),
    ({"audio": recording(seconds=0.1)}, "DURATION_INVALID"),
    ({"audio": recording()[:-15]}, "AUDIO_INVALID"),
    ({"audio": b"x" * (asr.MAX_AUDIO_BYTES + 1)}, "AUDIO_TOO_LARGE"),
    ({"model": "unlisted"}, "MODEL_OR_LANGUAGE_INVALID"),
    ({"language": "unsupported"}, "MODEL_OR_LANGUAGE_INVALID"),
    ({"api_key": "pza_synthetic\r\n"}, "KEY_UNAVAILABLE"),
    ({"transport": None}, "TRANSPORT_UNAVAILABLE"),
], ids=["invalid-wav", "short-recording", "truncated-recording", "oversize-recording", "unknown-model", "unknown-language", "invalid-key", "no-transport"])
def test_bad_request_never_leaves_process(kwargs, error):
    def handler(_):
        pytest.fail("A rejected recording reached the transport")
    with pytest.raises(PolzaTransportError, match="POLZA_ASR_" + error):
        invoke(handler, **kwargs)


@pytest.mark.parametrize(("status", "code"), [(302, 302), (401, 401), (402, 402), (429, 429)])
def test_no_retry_redirect_or_raw_error(status, code):
    seen = []
    def handler(req):
        seen.append(req.url)
        return httpx.Response(status, headers={"location": "https://example.invalid/"},
                              text="opaque sensitive upstream body")
    with pytest.raises(PolzaTransportError, match="^POLZA_ASR_HTTP_ERROR$") as err:
        invoke(handler)
    assert err.value.status_code == code
    assert len(seen) == 1


@pytest.mark.parametrize(("payload", "error"), [
    (b"<not-json>", "RESPONSE_INVALID"),
    (b"{}", "NO_TRANSCRIPT"),
    (b'{"text":"  "}', "NO_TRANSCRIPT"),
    (b"z" * (asr.MAX_TRANSCRIPT_RESPONSE + 1), "RESPONSE_TOO_LARGE"),
], ids=["bad-json", "missing-text", "blank-text", "oversize-reply"])
def test_rejects_bad_or_large_upstream_body(payload, error):
    with pytest.raises(PolzaTransportError, match="POLZA_ASR_" + error):
        invoke(lambda _: httpx.Response(200, content=payload))


def test_rejects_compressed_reply_before_decode():
    with pytest.raises(PolzaTransportError, match="RESPONSE_ENCODING"):
        invoke(lambda _: httpx.Response(200, headers={"content-encoding": "identity, br"}))


def test_connection_error_does_not_expose_details():
    def handler(req):
        raise httpx.ConnectError("opaque sensitive network detail", request=req)
    with pytest.raises(PolzaTransportError, match="^POLZA_ASR_CONNECTION_FAILED$"):
        invoke(handler)


def test_stream_stops_at_byte_limit(monkeypatch):
    monkeypatch.setattr(asr, "MAX_TRANSCRIPT_RESPONSE", 8192)
    events = []
    class LargeStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for i in range(4):
                events.append(i)
                yield b"y" * 8192
        async def aclose(self):
            events.append("closed")
    with pytest.raises(PolzaTransportError, match="RESPONSE_TOO_LARGE"):
        invoke(lambda _: httpx.Response(200, stream=LargeStream()))
    assert events == [0, 1, "closed"]


@pytest.mark.parametrize("configured", [None, "http://polza.ai", "/tmp/other.sock", "relative.sock"])
def test_missing_or_unapproved_socket_is_not_direct_egress(configured, monkeypatch):
    if configured is None:
        monkeypatch.delenv("POLZA_ASR_PRIVATE_SOCKET", raising=False)
    else:
        monkeypatch.setenv("POLZA_ASR_PRIVATE_SOCKET", configured)
    with pytest.raises(PolzaTransportError, match="^POLZA_ASR_TRANSPORT_UNAVAILABLE$"):
        asr.configured_polza_asr_transport()
