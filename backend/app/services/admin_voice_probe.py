
"""Trusted-admin voice preview without changing public voice settings."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time
from typing import Any

from fastapi import HTTPException, UploadFile
import httpx
import imageio_ffmpeg

from ..integrations import polza_asr
from ..integrations.polza import PolzaTransportError
from ..security.secret_store import SecretStoreError

_PROVIDER_SET = {"configured", "local", "qwen", "api", "auto", "polza"}
_KEY_NAME = "polza_api_key"
_MAX_INPUT = 8 * 1024 * 1024
_FORMAT = {
    "audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a",
    "audio/mpeg": "mp3", "audio/wav": "wav", "audio/x-wav": "wav",
}
_DEMUXER = {"webm": "matroska", "ogg": "ogg", "m4a": "mov", "mp3": "mp3"}
_SOCKET = Path("/run/izo-polza-asr/polza-asr.sock")


def polza_voice_preview_status(read_secret: Callable[[str], str]) -> dict[str, Any]:
    try:
        socket_ready = os.getenv("POLZA_ASR_PRIVATE_SOCKET") == str(_SOCKET) and stat.S_ISSOCK(_SOCKET.lstat().st_mode)
    except OSError:
        socket_ready = False
    try:
        key_ready = bool(read_secret(_KEY_NAME)) if socket_ready else False
    except SecretStoreError:
        key_ready = False
    return {"ready": socket_ready and key_ready, "socketReady": socket_ready,
            "keyConfigured": key_ready, "models": list(polza_asr.POLZA_ASR_MODELS)}


def _bounded_wav(audio: bytes, fmt: str) -> bytes:
    if fmt == "wav":
        return audio
    with tempfile.TemporaryDirectory(prefix="izo-asr-") as tmp:
        source, target = Path(tmp) / "in", Path(tmp) / "out.wav"
        source.write_bytes(audio)
        proc = subprocess.run(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-hide_banner", "-loglevel", "error",
             "-protocol_whitelist", "file,pipe", "-f", _DEMUXER[fmt], "-i", str(source),
             "-t", "121", "-vn", "-sn", "-dn", "-ac", "1", "-ar", "16000",
             "-c:a", "pcm_s16le", str(target)],
            timeout=18, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        if proc.returncode != 0 or not target.is_file() or target.stat().st_size > _MAX_INPUT:
            raise RuntimeError("VOICE_PREVIEW_CONVERSION_FAILED")
        return target.read_bytes()


async def _polza_preview(
    audio: bytes, fmt: str, language: str, model: str, read_secret: Callable[[str], str],
) -> tuple[str, dict[str, Any], str, str]:
    try:
        transport = polza_asr.configured_polza_asr_transport()
        key = await asyncio.to_thread(read_secret, _KEY_NAME)
    except (PolzaTransportError, SecretStoreError):
        raise HTTPException(503, "POLZA_ASR_NOT_CONFIGURED") from None
    if not key:
        raise HTTPException(503, "POLZA_ASR_KEY_UNAVAILABLE")
    try:
        wav = await asyncio.to_thread(_bounded_wav, audio, fmt)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        raise HTTPException(422, "POLZA_ASR_INVALID_RECORDING") from None
    try:
        text = await polza_asr.request_polza_asr(
            audio=wav, language=language, model=model, api_key=key,
            transport=transport, timeout_seconds=55,
        )
    except PolzaTransportError as exc:
        code = {401: "POLZA_ASR_KEY_REJECTED", 402: "POLZA_ASR_PROVIDER_BALANCE",
                429: "POLZA_ASR_TRY_LATER"}.get(exc.status_code, exc.code)
        status = 422 if exc.code in {"POLZA_ASR_AUDIO_INVALID", "POLZA_ASR_DURATION_INVALID",
                                    "POLZA_ASR_AUDIO_TOO_LARGE"} else 502
        raise HTTPException(status, code) from None
    return text, {}, "polza", model


async def run_voice_preview(
    file: UploadFile, *, provider: str, language: str, model: str,
    polza_confirmed: bool, read_secret: Callable[[str], str], config: Callable[[], dict[str, Any]],
    transcribe_default: Callable[..., Any],
) -> dict[str, Any]:
    if provider not in _PROVIDER_SET:
        raise HTTPException(400, "Неизвестный голосовой провайдер.")
    if provider == "polza":
        if not polza_confirmed:
            raise HTTPException(409, "POLZA_ASR_CONFIRM_UPLOAD")
        if model not in polza_asr.POLZA_ASR_MODELS or language not in {"ru", "en"}:
            raise HTTPException(422, "POLZA_ASR_MODEL_OR_LANGUAGE_INVALID")
    audio = await file.read(_MAX_INPUT + 1)
    if not audio:
        raise HTTPException(400, "Аудиофайл пуст.")
    if len(audio) > _MAX_INPUT:
        raise HTTPException(413, "Аудиофайл слишком большой.")
    fmt = _FORMAT.get((file.content_type or "").lower()) or Path(file.filename or "").suffix.lower().lstrip(".")
    if fmt not in {"webm", "ogg", "m4a", "mp3", "wav"}:
        raise HTTPException(415, "Формат аудиофайла не поддерживается.")
    started = time.monotonic()
    if provider == "polza":
        text, payload, used_provider, used_model = await _polza_preview(audio, fmt, language, model, read_secret)
    else:
        try:
            text, payload, used_provider, used_model = await transcribe_default(
                audio, fmt, "русском" if language == "ru" else "английском", config(),
                None if provider == "configured" else provider,
            )
        except (httpx.HTTPError, RuntimeError) as exc:
            raise HTTPException(502, str(exc)) from exc
    return {"ok": True, "text": text, "provider": used_provider, "model": used_model,
            "latencyMs": round((time.monotonic() - started) * 1000),
            "usage": payload.get("usage") if isinstance(payload, dict) and isinstance(payload.get("usage"), dict) else {}}
