"""Exact supplier receipts through the existing private Studio adapter."""
import asyncio
from decimal import Decimal

import httpx
import pytest

from app.integrations import polza_studio as wire


class Raw(httpx.AsyncByteStream):
    def __init__(self, payload):
        self.payload = payload

    async def __aiter__(self):
        yield self.payload


def test_status_keeps_above_cap_distinct_and_binary_intact(monkeypatch):
    calls = []
    artifact = b"ID3" + bytes(range(32))

    async def response(req):
        calls.append((req.method, req.url.host, req.url.path))
        if req.url.path.startswith("/artifact/"):
            return httpx.Response(200, stream=Raw(artifact))
        return httpx.Response(200, stream=Raw(
            b'{"usage":{"cost_rub":4.000000000000000001},"data":[{}]}'
        ))

    def transport(**opts):
        assert opts == {"uds": wire.SOCKET, "retries": 0, "trust_env": False}
        return httpx.MockTransport(response)

    runner = wire.Relay("pza_synthetic_only")
    monkeypatch.setattr(wire, "enabled", lambda: True)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)

    async def flow():
        x = await runner.status("gen_12345678")
        assert x["usage"]["cost_rub"] == Decimal("4.000000000000000001")
        with pytest.raises(ValueError, match="unconfirmed cost"):
            wire.receipt(x, {"price":{"cost":"4.00"},"kind":"music"})
        assert await runner.download("gen_12345678", 0) == artifact

    asyncio.run(flow())
    assert calls == [
        ("GET", "polza-studio.invalid", "/api/v1/media/gen_12345678"),
        ("GET", "polza-studio.invalid", "/artifact/gen_12345678/0"),
    ]


def test_equal_alias_and_nonmonetary_numeric_compatibility():
    x = wire._decode_result(
        b'{"usage":{"cost_rub":3.6100000000000000001,"cost":"3.6100000000000000001"},'
        b'"data":[{"embedding":[0,0.2,-0.125]}]}'
    )
    assert wire.receipt(x, {"price":{"cost":"4.00"},"kind":"music"}) == ("3.6100000000000000001", 1)
    assert tuple(map(type, x["data"][0]["embedding"])) == (int, float, float)


@pytest.mark.parametrize("raw", [
    b'{"usage":{"cost":true}}',
    b'{"usage":{"cost":1e-999}}',
    b'{"usage":{"cost":NaN}}',
    b'{"usage":{"cost":1,"cost":2}}',
    b'{"usage":{},"usage":{}}',
    b'{"x":1e999}',
    b'{"x":"\xff"}',
    b'null',
])
def test_ambiguous_or_unbounded_wire_values_fail_closed(raw):
    with pytest.raises(ValueError):
        wire._decode_result(raw)
