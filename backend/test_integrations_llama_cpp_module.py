"""Mocked-loopback characterization tests for the local llama.cpp boundary; every test fakes the server with httpx.MockTransport (no real server, GPU, credentials, external host or paid provider)."""

from __future__ import annotations

import asyncio
import gzip
import json
import re

import httpx
import pytest

from app.integrations import llama_cpp as boundary
from app.integrations.llama_cpp import fetch_llama_cpp_models_status, llama_cpp_base_url, parse_llama_cpp_models, request_llama_cpp_chat_message, stream_llama_cpp_chat_message

MODEL_ID = "qwen3-35b-xl-school"


def run(coro):
    return asyncio.run(coro)


def collect(stream):
    async def drain():
        return [piece async for piece in stream]
    return asyncio.run(drain())


def sse(chunks, done=True):
    lines = [f"data: {json.dumps(chunk, ensure_ascii=False)}" for chunk in chunks]
    if done:
        lines.append("data: [DONE]")
    return ("\n\n".join(lines) + "\n\n").encode()


def delta(text):
    return {"choices": [{"delta": {"role": "assistant", "content": text}, "index": 0}]}


def counted_body(chunks, counter):
    async def body():
        for payload in chunks:
            counter[0] += 1
            yield payload
    return body()


def test_base_url_uses_environment_and_removes_trailing_slashes(monkeypatch):
    monkeypatch.setenv("LLAMA_CPP_BASE_URL", "http://llama.internal:8080///")
    assert llama_cpp_base_url() == "http://llama.internal:8080"
    assert llama_cpp_base_url("http://127.0.0.1:8080/") == "http://127.0.0.1:8080"


def test_default_base_url_is_loopback_only():
    assert llama_cpp_base_url().startswith("http://127.0.0.1:")


def test_catalog_reads_openai_models_endpoint_and_bounds_rows():
    seen: list[httpx.Request] = []
    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        rows = [{"id": MODEL_ID, "object": "model", "owned_by": "school", "extra": "discarded"}]
        rows += [{"id": f"model-{index}"} for index in range(boundary.MAX_CATALOG_MODELS)]
        rows += ["not-a-row", {"id": "  "}, {"owned_by": "no-id"}]
        return httpx.Response(200, json={"data": rows, "object": "list"})
    result = run(fetch_llama_cpp_models_status(base_url="http://llama.test", transport=httpx.MockTransport(handler)))
    assert result["ok"] is True
    assert result["baseUrl"] == "http://llama.test"
    assert result["models"][0] == {"id": MODEL_ID, "ownedBy": "school"}
    assert len(result["models"]) == boundary.MAX_CATALOG_MODELS
    assert [request.url.path for request in seen] == ["/v1/models"]
    assert seen[0].method == "GET"


@pytest.mark.parametrize(
    ("response", "expected_error"),
    [
        (httpx.Response(200, json={"data": {"id": "not-a-list"}}), None),
        (httpx.Response(200, json=[]), None),
        (httpx.Response(503, json={"error": "unavailable"}), "HTTPStatusError"),
        (httpx.Response(200, content=b"not-json"), "RuntimeError"),
        (httpx.Response(200, content=b"x" * (boundary.MAX_CATALOG_BYTES + 1), headers={"Content-Type": "application/json"}), "RuntimeError"),
        (httpx.Response(200, content=gzip.compress(b"{}"), headers={"Content-Type": "application/json", "Content-Encoding": "gzip"}), "RuntimeError"),
    ],
)


def test_catalog_preserves_safe_fallbacks(response: httpx.Response, expected_error: str | None):
    async def handler(_request: httpx.Request) -> httpx.Response:
        return response
    result = run(fetch_llama_cpp_models_status(base_url="http://llama.test", transport=httpx.MockTransport(handler)))
    if expected_error is None:
        assert result == {"ok": True, "baseUrl": "http://llama.test", "models": []}
    else:
        assert result == {"ok": False, "baseUrl": "http://llama.test", "models": [], "error": expected_error}


def test_catalog_hides_connection_error_details():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("secret internal detail", request=request)
    result = run(fetch_llama_cpp_models_status(base_url="http://llama.test", transport=httpx.MockTransport(handler)))
    assert result == {"ok": False, "baseUrl": "http://llama.test", "models": [], "error": "ConnectError"}


def test_parse_models_degrades_invalid_payloads():
    assert parse_llama_cpp_models(None) == []
    assert parse_llama_cpp_models({"data": None}) == []
    assert parse_llama_cpp_models([{"id": "x"}]) == []


def test_buffered_chat_forces_stream_off_and_returns_content():
    body = {"model": MODEL_ID, "messages": [{"role": "user", "content": "привет"}], "temperature": 0.35}
    seen: list[httpx.Request] = []
    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "готово"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 1},
        })
    content, payload = run(request_llama_cpp_chat_message(
        body={**body, "stream": True},  # Caller cannot flip the buffered contract.
        timeout_seconds=9,
        base_url="http://llama.test/",
        transport=httpx.MockTransport(handler),
    ))
    assert content == "готово"
    assert payload["usage"]["completion_tokens"] == 1
    assert len(seen) == 1
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/v1/chat/completions"
    assert json.loads(seen[0].content)["stream"] is False


def test_buffered_chat_tolerates_empty_content_for_application_parser():
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"other": "value"}}]})
    content, payload = run(request_llama_cpp_chat_message(body={}, timeout_seconds=3, transport=httpx.MockTransport(handler)))
    assert content == ""
    assert payload["choices"][0]["message"]["other"] == "value"


def test_buffered_chat_status_error_never_leaks_response_body():
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "secret upstream detail"}})
    with pytest.raises(RuntimeError, match=r"^llama\.cpp вернула ошибку 429\.$") as excinfo:
        run(request_llama_cpp_chat_message(body={}, timeout_seconds=3, transport=httpx.MockTransport(handler)))
    assert "secret" not in str(excinfo.value)


@pytest.mark.parametrize(
    "payload",
    [
        {"choices": []},
        {"choices": "not-a-list"},
        {},
        [],
    ],
)


def test_buffered_chat_rejects_malformed_payload(payload):
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)
    with pytest.raises(RuntimeError, match=r"^llama\.cpp (не вернула ответ чата|вернула недопустимый ответ)\.$"):
        run(request_llama_cpp_chat_message(body={}, timeout_seconds=3, transport=httpx.MockTransport(handler)))


def test_buffered_chat_rejects_oversized_response(monkeypatch):
    monkeypatch.setattr(boundary, "MAX_CATALOG_BYTES", 16)
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "x" * 64}}]})
    with pytest.raises(RuntimeError, match=r"^llama\.cpp вернула слишком большой ответ\.$"):
        run(request_llama_cpp_chat_message(body={}, timeout_seconds=3, transport=httpx.MockTransport(handler)))


def test_stream_forces_stream_on_and_yields_text_increments():
    body = {"model": MODEL_ID, "messages": [{"role": "user", "content": "расскажи"}]}
    seen: list[httpx.Request] = []
    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        events = sse([
            {"choices": [{"delta": {"role": "assistant"}, "index": 0}]},  # No content: skipped.
            delta("Раз "),
            delta("два "),
            {"choices": []},  # Empty choices: skipped.
            delta("три"),
        ])
        return httpx.Response(200, headers={"Content-Type": "text/event-stream; charset=utf-8"}, content=events)
    pieces = collect(stream_llama_cpp_chat_message(
        body={**body, "stream": False},  # Caller cannot flip the streamed contract.
        timeout_seconds=9,
        base_url="http://llama.test",
        transport=httpx.MockTransport(handler),
    ))
    assert pieces == ["Раз ", "два ", "три"]
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/v1/chat/completions"
    assert json.loads(seen[0].content)["stream"] is True


def test_stream_requires_done_termination():
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse([delta("текст")], done=False))
    with pytest.raises(RuntimeError, match=r"^llama\.cpp завершила поток без сигнала окончания\.$"):
        collect(stream_llama_cpp_chat_message(body={}, timeout_seconds=3, transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("content", [
    b'data: {"choices": [{"delta": ' + b'\n\ndata: [DONE]\n\n',
    b'data: "just-a-string"\n\ndata: [DONE]\n\n',
])


def test_stream_rejects_malformed_chunk(content):
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=content)
    with pytest.raises(RuntimeError, match=r"^llama\.cpp вернула повреждённый фрагмент потока\.$"):
        collect(stream_llama_cpp_chat_message(body={}, timeout_seconds=3, transport=httpx.MockTransport(handler)))


def test_stream_rejects_wrong_content_type():
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "application/json"}, content=sse([delta("текст")]))
    with pytest.raises(RuntimeError, match=r"^llama\.cpp вернула неподдерживаемый формат потока\.$"):
        collect(stream_llama_cpp_chat_message(body={}, timeout_seconds=3, transport=httpx.MockTransport(handler)))


def test_stream_status_error_never_leaks_response_body():
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, headers={"Content-Type": "text/event-stream"}, content=sse([delta("secret detail")]))
    with pytest.raises(RuntimeError, match=r"^llama\.cpp вернула ошибку 500\.$") as excinfo:
        collect(stream_llama_cpp_chat_message(body={}, timeout_seconds=3, transport=httpx.MockTransport(handler)))
    assert "secret" not in str(excinfo.value)


@pytest.mark.parametrize(("limit_name", "limit_value", "events", "expected"), [
    ("MAX_STREAM_BYTES", 32, [delta("x" * 24)] * 6, "слишком большой поток"),
    ("MAX_STREAM_CHUNKS", 2, [delta("x")] * 6, "слишком много фрагментов потока"),
])


def test_stream_enforces_stream_limits(monkeypatch, limit_name, limit_value, events, expected):
    monkeypatch.setattr(boundary, limit_name, limit_value)
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse(events))
    with pytest.raises(RuntimeError, match=rf"^llama\.cpp вернула {re.escape(expected)}\.$"):
        collect(stream_llama_cpp_chat_message(body={}, timeout_seconds=3, transport=httpx.MockTransport(handler)))


def test_buffered_chat_refuses_compressed_response_before_decoding():
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "application/json", "Content-Encoding": "gzip"}, content=gzip.compress(b'{"choices": []}'))
    with pytest.raises(RuntimeError, match=r"^llama\.cpp вернула сжатый поток\.$"):
        run(request_llama_cpp_chat_message(body={}, timeout_seconds=3, transport=httpx.MockTransport(handler)))


def test_catalog_stops_reading_at_the_byte_cap(monkeypatch):
    monkeypatch.setattr(boundary, "MAX_CATALOG_BYTES", 64)
    read_chunks = [0]
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "application/json"}, content=counted_body([b"x" * 4096] * 200, read_chunks))
    result = run(fetch_llama_cpp_models_status(base_url="http://llama.test", transport=httpx.MockTransport(handler)))
    assert result["ok"] is False
    assert 0 < read_chunks[0] <= 2  # The cap stops the read mid-stream, not after full buffering.


def test_buffered_chat_rejects_malformed_success_json_without_leaking():
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b'{"choices": [{"message": {"content": "SECRET-MARKER"')
    with pytest.raises(RuntimeError, match=r"^llama\.cpp вернула недопустимый ответ\.$") as excinfo:
        run(request_llama_cpp_chat_message(body={}, timeout_seconds=3, transport=httpx.MockTransport(handler)))
    assert "SECRET-MARKER" not in str(excinfo.value)


def test_stream_enforces_absolute_deadline():
    started = False
    async def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal started
        started = True
        await asyncio.sleep(1)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse([delta("текст")]))
    with pytest.raises(TimeoutError):
        collect(stream_llama_cpp_chat_message(body={}, timeout_seconds=0.05, transport=httpx.MockTransport(handler)))
    assert started


@pytest.mark.parametrize(("extra_headers", "chunk", "limit", "expected", "reads"), [
    ({"Content-Encoding": "gzip"}, b"x" * 4096, None, "сжатый поток", 0),
    ({}, b"x" * 2048, 4096, "слишком большой поток", 3),
])


def test_stream_refuses_compressed_and_caps_encoded_bytes(monkeypatch, extra_headers, chunk, limit, expected, reads):
    if limit is not None:
        monkeypatch.setattr(boundary, "MAX_STREAM_BYTES", limit)
    read_chunks = [0]
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/event-stream", **extra_headers}, content=counted_body([chunk] * 100, read_chunks))
    with pytest.raises(RuntimeError, match=rf"^llama\.cpp вернула {re.escape(expected)}\.$"):
        collect(stream_llama_cpp_chat_message(body={}, timeout_seconds=3, transport=httpx.MockTransport(handler)))
    assert read_chunks[0] == reads  # gzip: refused on the header, zero bytes read. Cap: 2048x3 > 4096 mid-accumulation, no complete line.


def test_stream_deadline_never_cancels_a_slow_consumer():
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse([delta("раз"), delta("два")]))
    async def consume():
        pieces = []
        async for piece in stream_llama_cpp_chat_message(body={}, timeout_seconds=0.2, transport=httpx.MockTransport(handler)):
            pieces.append(piece)
            await asyncio.sleep(0.5)  # The consumer deliberately outlives the deadline between pulls.
        return pieces
    assert run(consume()) == ["раз", "два"]  # No timeout may stay open across a yield and cancel this frame.


def test_package_export_matches_module_surface():
    from app import integrations
    for name in ("fetch_llama_cpp_models_status", "llama_cpp_base_url", "parse_llama_cpp_models", "request_llama_cpp_chat_message", "stream_llama_cpp_chat_message"):
        assert getattr(integrations, name) is getattr(boundary, name)
