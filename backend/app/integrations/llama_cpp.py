"""Small, import-safe OpenAI-compatible HTTP boundary for local llama.cpp servers.

This module is a discovery/generation boundary only: it is not wired into any
route, service or configuration. Tests fake it with loopback transports and
must never reach a real server, credentials or paid providers.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, AsyncIterator

import httpx

DEFAULT_LLAMA_CPP_BASE_URL = "http://127.0.0.1:8080"
MAX_CATALOG_BYTES = 1024 * 1024
MAX_CATALOG_MODELS = 256
MAX_STREAM_BYTES = 4 * 1024 * 1024
MAX_STREAM_CHUNKS = 8192


def llama_cpp_base_url(value: str | None = None) -> str:
    """Return the configured llama.cpp origin without a trailing slash."""

    return (value if value is not None else os.getenv("LLAMA_CPP_BASE_URL", DEFAULT_LLAMA_CPP_BASE_URL)).rstrip("/")


def _client_options(
    timeout_seconds: float,
    transport: httpx.AsyncBaseTransport | None,
) -> dict[str, Any]:
    options: dict[str, Any] = {"timeout": timeout_seconds}
    if transport is not None:
        options["transport"] = transport
    return options


async def _read_bounded(response: httpx.Response, limit: int, message: str) -> bytes:
    """Read a response body while enforcing a hard byte cap, so an oversized
    upstream answer is rejected mid-read instead of after full buffering. The
    error is a fixed message: no upstream content ever enters the exception."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > limit:
            raise RuntimeError(message)
        chunks.append(chunk)
    return b"".join(chunks)


def parse_llama_cpp_models(payload: Any) -> list[dict[str, Any]]:
    """Parse the OpenAI ``/v1/models`` ``data[]`` shape into bounded rows.

    Unknown keys are discarded; malformed rows and anything beyond the row
    limit never reach the caller. Invalid payloads degrade to an empty list.
    """

    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, list):
        return []
    models: list[dict[str, Any]] = []
    for row in data[:MAX_CATALOG_MODELS]:
        if not isinstance(row, dict):
            continue
        model_id = row.get("id")
        if not isinstance(model_id, str) or not model_id.strip():
            continue
        entry: dict[str, Any] = {"id": model_id.strip()}
        owned_by = row.get("owned_by")
        if isinstance(owned_by, str) and owned_by.strip():
            entry["ownedBy"] = owned_by.strip()
        models.append(entry)
    return models


async def fetch_llama_cpp_models_status(
    *,
    base_url: str | None = None,
    timeout_seconds: float = 3,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Read ``/v1/models`` with the non-raising degraded contract."""

    resolved_base_url = llama_cpp_base_url(base_url)
    try:
        async with httpx.AsyncClient(**_client_options(timeout_seconds, transport)) as client:
            async with client.stream("GET", f"{resolved_base_url}/v1/models") as response:
                response.raise_for_status()
                raw = await _read_bounded(response, MAX_CATALOG_BYTES, "llama.cpp вернула слишком большой ответ.")
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            raise RuntimeError("llama.cpp вернула недопустимый ответ.") from None
        return {"ok": True, "baseUrl": resolved_base_url, "models": parse_llama_cpp_models(payload)}
    except Exception as exc:
        return {
            "ok": False,
            "baseUrl": resolved_base_url,
            "models": [],
            "error": type(exc).__name__,
        }


async def request_llama_cpp_chat_message(
    *,
    body: dict[str, Any],
    timeout_seconds: float,
    base_url: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[str, Any]:
    """POST a buffered ``/v1/chat/completions`` request and return its text.

    ``stream`` is forced off regardless of the caller body. HTTP failures
    raise a status-only error that never embeds the response body.
    """

    resolved_base_url = llama_cpp_base_url(base_url)
    request_body = {**body, "stream": False}
    async with httpx.AsyncClient(**_client_options(timeout_seconds, transport)) as client:
        async with client.stream("POST", f"{resolved_base_url}/v1/chat/completions", json=request_body) as response:
            if response.status_code >= 400:
                raise RuntimeError(f"llama.cpp вернула ошибку {response.status_code}.")
            raw = await _read_bounded(response, MAX_CATALOG_BYTES, "llama.cpp вернула слишком большой ответ.")
    try:
        payload = json.loads(raw) if raw else {}
    except ValueError:
        raise RuntimeError("llama.cpp вернула недопустимый ответ.") from None
    if not isinstance(payload, dict):
        raise RuntimeError("llama.cpp вернула недопустимый ответ.")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise RuntimeError("llama.cpp не вернула ответ чата.")
    message = choices[0].get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return (content if isinstance(content, str) else ""), payload


def _sse_delta_content(chunk: Any) -> str:
    """Extract one streamed text increment from a chat-completions chunk."""

    if not isinstance(chunk, dict):
        raise RuntimeError("llama.cpp вернула повреждённый фрагмент потока.")
    choices = chunk.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    delta = first.get("delta") if isinstance(first, dict) else None
    content = delta.get("content") if isinstance(delta, dict) else None
    return content if isinstance(content, str) else ""


async def stream_llama_cpp_chat_message(
    *,
    body: dict[str, Any],
    timeout_seconds: float,
    base_url: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[str]:
    """Consume an SSE ``/v1/chat/completions`` stream and yield text increments.

    ``stream`` is forced on. The stream must terminate with ``data: [DONE]``
    inside bounded size/chunk limits; anything else raises a status-only error.
    """

    resolved_base_url = llama_cpp_base_url(base_url)
    request_body = {**body, "stream": True}
    async with httpx.AsyncClient(**_client_options(timeout_seconds, transport)) as client:
        async with asyncio.timeout(timeout_seconds):  # One absolute deadline for the whole streamed exchange.
            async with client.stream("POST", f"{resolved_base_url}/v1/chat/completions", json=request_body) as response:
                if response.status_code >= 400:
                    raise RuntimeError(f"llama.cpp вернула ошибку {response.status_code}.")
                content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if content_type != "text/event-stream":
                    raise RuntimeError("llama.cpp вернула неподдерживаемый формат потока.")
                finished = False
                consumed_bytes = 0
                consumed_chunks = 0
                async for line in response.aiter_lines():
                    consumed_bytes += len(line.encode()) + 1
                    if consumed_bytes > MAX_STREAM_BYTES:
                        raise RuntimeError("llama.cpp вернула слишком большой поток.")
                    text = line.strip()
                    if not text.startswith("data:"):
                        continue
                    data = text[len("data:"):].strip()
                    if data == "[DONE]":
                        finished = True
                        break
                    if not data:
                        continue
                    consumed_chunks += 1
                    if consumed_chunks > MAX_STREAM_CHUNKS:
                        raise RuntimeError("llama.cpp вернула слишком много фрагментов потока.")
                    try:
                        chunk = json.loads(data)
                    except (json.JSONDecodeError, ValueError):
                        raise RuntimeError("llama.cpp вернула повреждённый фрагмент потока.") from None
                    piece = _sse_delta_content(chunk)
                    if piece:
                        yield piece
    if not finished:
        raise RuntimeError("llama.cpp завершила поток без сигнала окончания.")