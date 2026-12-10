"""Explicit Polza speech transcription. This adapter does not enable a route."""
from __future__ import annotations

import asyncio
import json
import os
import re
import socket
from io import BytesIO
from typing import Final
import wave

import httpx

from .polza import POLZA_BASE_URL, PolzaTransportError


POLZA_ASR_MODELS: Final = ("ai-sage/gigaam-v3", "openai/whisper-large-v3-turbo")
MAX_AUDIO_BYTES: Final = 8 * 1024 * 1024
MAX_AUDIO_SECONDS: Final = 120
MIN_AUDIO_SECONDS: Final = 0.5
MAX_TRANSCRIPT_RESPONSE: Final = 128 * 1024
_API_KEY = re.compile(r"pza_[A-Za-z0-9_-]{8,508}")


def _canonical_recording(data: bytes) -> bytes:
    if not isinstance(data, bytes) or len(data) > MAX_AUDIO_BYTES:
        raise PolzaTransportError("POLZA_ASR_AUDIO_TOO_LARGE")
    try:
        # The app's existing WAV conversion must run before this boundary.
        # Check actual frames, not a duration claimed by the browser or header alone.
        with wave.open(BytesIO(data), "rb") as wav:
            channels, width, rate, frames = (
                wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()
            )
            if channels not in (1, 2) or width != 2 or not 8_000 <= rate <= 48_000:
                raise PolzaTransportError("POLZA_ASR_AUDIO_INVALID")
            if not rate * MIN_AUDIO_SECONDS <= frames <= rate * MAX_AUDIO_SECONDS:
                raise PolzaTransportError("POLZA_ASR_DURATION_INVALID")
            samples = wav.readframes(frames)
            if len(samples) != frames * channels * width:
                raise PolzaTransportError("POLZA_ASR_AUDIO_INVALID")
    except (wave.Error, EOFError, ValueError):
        raise PolzaTransportError("POLZA_ASR_AUDIO_INVALID") from None
    clean = BytesIO()
    with wave.open(clean, "wb") as wav:
        wav.setparams((channels, width, rate, frames, "NONE", "not compressed"))
        wav.writeframes(samples)
    return clean.getvalue()


class _AsrUnixTransport(httpx.AsyncBaseTransport):
    """Fixed TLS app target, sent only through the dedicated private socket."""
    def __init__(self, socket_path: str):
        self.inner = httpx.AsyncHTTPTransport(uds=socket_path, trust_env=False)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method != "POST" or str(request.url) != POLZA_BASE_URL + "/audio/transcriptions":
            raise PolzaTransportError("POLZA_ASR_TRANSPORT_TARGET_INVALID")
        headers = httpx.Headers(request.headers)
        headers["Host"] = "polza-asr-relay.invalid"
        local = httpx.Request(
            "POST", "http://polza-asr-relay.invalid/api/v1/audio/transcriptions",
            headers=headers, stream=request.stream, extensions=request.extensions,
        )
        return await self.inner.handle_async_request(local)

    async def aclose(self) -> None:
        await self.inner.aclose()


def configured_polza_asr_transport() -> httpx.AsyncBaseTransport:
    path = os.getenv("POLZA_ASR_PRIVATE_SOCKET")
    if path != "/run/izo-polza-asr/polza-asr.sock" or not hasattr(socket, "AF_UNIX"):
        raise PolzaTransportError("POLZA_ASR_TRANSPORT_UNAVAILABLE")
    return _AsrUnixTransport(path)


async def request_polza_asr(
    *, audio: bytes, language: str, model: str, api_key: str,
    transport: httpx.AsyncBaseTransport, timeout_seconds: float = 30,
) -> str:
    """Send only to the fixed provider endpoint over an approved injected transport."""
    if not isinstance(api_key, str) or not _API_KEY.fullmatch(api_key):
        raise PolzaTransportError("POLZA_ASR_KEY_UNAVAILABLE")
    if model not in POLZA_ASR_MODELS or language not in ("ru", "en"):
        raise PolzaTransportError("POLZA_ASR_MODEL_OR_LANGUAGE_INVALID")
    if not isinstance(transport, httpx.AsyncBaseTransport):
        raise PolzaTransportError("POLZA_ASR_TRANSPORT_UNAVAILABLE")
    if type(timeout_seconds) not in (int, float) or not 1 <= timeout_seconds <= 60:
        raise PolzaTransportError("POLZA_ASR_TIMEOUT_INVALID")
    audio = _canonical_recording(audio)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    try:
        async with asyncio.timeout(timeout_seconds):
            async with httpx.AsyncClient(
                timeout=timeout_seconds, transport=transport, follow_redirects=False, trust_env=False,
            ) as client:
                async with client.stream(
                    "POST", POLZA_BASE_URL + "/audio/transcriptions", headers=headers,
                    data={"model": model, "language": language},
                    files={"file": ("recording.wav", audio, "audio/wav")},
                ) as response:
                    if response.status_code != 200:
                        # Do not consume or reflect opaque vendor errors about audio or key.
                        raise PolzaTransportError("POLZA_ASR_HTTP_ERROR", status_code=response.status_code)
                    if any(part.strip().lower() not in ("", "identity") for part in
                           response.headers.get("content-encoding", "").split(",")):
                        raise PolzaTransportError("POLZA_ASR_RESPONSE_ENCODING")
                    raw = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=8192):
                        if len(raw) + len(chunk) > MAX_TRANSCRIPT_RESPONSE:
                            raise PolzaTransportError("POLZA_ASR_RESPONSE_TOO_LARGE")
                        raw.extend(chunk)
    except (TimeoutError, httpx.TimeoutException):
        raise PolzaTransportError("POLZA_ASR_TIMEOUT") from None
    except (httpx.HTTPError, OSError):
        raise PolzaTransportError("POLZA_ASR_CONNECTION_FAILED") from None
    try:
        parsed = json.loads(raw)
    except (ValueError, RecursionError):
        raise PolzaTransportError("POLZA_ASR_RESPONSE_INVALID") from None
    text = parsed.get("text") if isinstance(parsed, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise PolzaTransportError("POLZA_ASR_NO_TRANSCRIPT")
    return text.strip()[:2000]
