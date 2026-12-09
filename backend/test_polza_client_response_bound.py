"""Bounded streaming read and identity-only encoding for the Polza client.

POLZA-TRANSPORT-001 (#284) buffered the whole response body and checked
MAX_RESPONSE_BYTES only after the read, so the cap was not a bound on the
read path. This module pins the bounded replacement on tiny synthetic bodies
only: identity encoding is negotiated, any actual non-identity Content-Encoding
is rejected before the body is consumed, the remaining budget is checked before
each append, and a rejected response closes the stream without draining the
remainder. Ordinary 200 and safe 4xx responses keep their exact previous
behavior. No network, no real secrets, no live provider; the fake transport is
injected like every other Polza test double.
"""

from __future__ import annotations

import asyncio
import gzip
import io

import httpx
import pytest

import app.integrations.polza as polza
from app.integrations.polza import PolzaTransportError, fetch_polza_models

API_KEY = "pza_test_nonproduction_key_123456"


class _CountingAsyncStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]):
        self._chunks = chunks
        self.read_chunks = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self._chunks:
            self.read_chunks += 1
            yield chunk

    async def aclose(self):
        self.closed = True


class _RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self, response: httpx.Response):
        self._response = response
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._response


def _fetch(transport: httpx.AsyncBaseTransport):
    return asyncio.run(fetch_polza_models(api_key=API_KEY, transport=transport))


def test_identity_encoding_is_negotiated():
    transport = _RecordingTransport(httpx.Response(200, content=b'{"data": []}'))
    rows = _fetch(transport)
    assert rows == []
    assert transport.requests[0].headers["accept-encoding"] == "identity"


def test_cap_fires_mid_read_and_closes_stream_undrained(monkeypatch):
    monkeypatch.setattr(polza, "MAX_RESPONSE_BYTES", 8)
    stream = _CountingAsyncStream([b"x" * 8] * 4)
    transport = _RecordingTransport(httpx.Response(200, stream=stream))
    with pytest.raises(PolzaTransportError) as error:
        _fetch(transport)
    assert error.value.code == "POLZA_RESPONSE_TOO_LARGE"
    assert len(transport.requests) == 1
    assert stream.read_chunks == 2
    assert stream.closed is True


def test_single_oversized_chunk_is_rejected_before_append(monkeypatch):
    monkeypatch.setattr(polza, "MAX_RESPONSE_BYTES", 8)
    stream = _CountingAsyncStream([b"x" * 1024])
    transport = _RecordingTransport(httpx.Response(200, stream=stream))
    with pytest.raises(PolzaTransportError) as error:
        _fetch(transport)
    assert error.value.code == "POLZA_RESPONSE_TOO_LARGE"
    assert stream.read_chunks == 1
    assert stream.closed is True


def _gzip_bytes(body: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz:
        gz.write(body)
    return buf.getvalue()


def test_non_identity_encoding_is_rejected_before_any_body_read():
    payload = _gzip_bytes(b'{"data": []}')
    stream = _CountingAsyncStream([payload])
    transport = _RecordingTransport(
        httpx.Response(200, stream=stream, headers={"Content-Encoding": "gzip"}),
    )
    with pytest.raises(PolzaTransportError) as error:
        _fetch(transport)
    assert error.value.code == "POLZA_CONTENT_ENCODING_UNSUPPORTED"
    assert stream.read_chunks == 0
    assert stream.closed is True
    assert len(transport.requests) == 1


def test_identity_content_encoding_is_allowed_and_stream_closes():
    body = b'{"data": [{"id": "m1", "name": "M1"}]}'
    stream = _CountingAsyncStream([body])
    transport = _RecordingTransport(
        httpx.Response(200, stream=stream, headers={"Content-Encoding": "identity"}),
    )
    rows = _fetch(transport)
    assert [row["id"] for row in rows] == ["polza:m1"]
    assert stream.closed is True


def test_ordinary_response_still_parses():
    body = (
        b'{"data": [{"id": "m1", "name": "M1", "pricing": '
        b'{"currency": "RUB", "prompt_per_million": "5", "completion_per_million": "10"}}]}'
    )
    transport = _RecordingTransport(httpx.Response(200, content=body))
    rows = _fetch(transport)
    assert len(rows) == 1
    assert len(transport.requests) == 1


def test_non_2xx_oversized_body_stays_bounded(monkeypatch):
    monkeypatch.setattr(polza, "MAX_RESPONSE_BYTES", 8)
    stream = _CountingAsyncStream([b"x" * 8] * 4)
    transport = _RecordingTransport(httpx.Response(402, stream=stream))
    with pytest.raises(PolzaTransportError) as error:
        _fetch(transport)
    assert error.value.code == "POLZA_RESPONSE_TOO_LARGE"
    assert error.value.status_code == 402
    assert stream.closed is True
