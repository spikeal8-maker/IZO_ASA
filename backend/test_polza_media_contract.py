"""Offline contract checks: no credentials, no live submission."""
import asyncio
import json
import secrets
from decimal import Decimal

import httpx
import pytest

from app.integrations.polza import PolzaTransportError
from app.integrations.polza_media import IMAGE_MODEL, NANO_BANANA_MODEL, MAX_RESPONSE_BYTES, PolzaImageMockTransport, parse_image_status


def record(status="pending", **fields):
    return {"object": "media.generation", "id": "aig_fixture1", "model": IMAGE_MODEL, "status": status, **fields}


def test_one_submit_then_status_with_rub_and_owned_cdn():
    calls = []

    def fixture(request):
        calls.append(request)
        assert "authorization" not in request.headers
        if request.method == "POST":
            assert request.url.path == "/api/v1/media"
            assert json.loads(request.content) == {"model": IMAGE_MODEL, "input": {"prompt": "blue square", "aspect_ratio": "1:1", "image_resolution": "1K"}, "async": True}
            return httpx.Response(201, json=record())
        assert request.url.path == "/api/v1/media/aig_fixture1"
        return httpx.Response(200, json=record("completed", data={"url": "https://s3.polza.ai/f/123/aig_fixture1.jpg"}, usage={"cost_rub": 1.25, "cost": 1.25}))

    async def run():
        client = PolzaImageMockTransport(httpx.MockTransport(fixture))
        submitted = await client.submit(" blue square ")
        assert submitted.status == "pending" and submitted.cost_rub is None
        completed = await client.status(submitted.id)
        assert completed.cost_rub == Decimal("1.25") and completed.result_url.endswith(".jpg")

    asyncio.run(run())
    assert [r.method for r in calls] == ["POST", "GET"]


def test_nano_banana_text_only_payload_and_exact_response_model():
    requests = []
    def fixture(request):
        requests.append(request.method)
        if request.method == "POST":
            assert json.loads(request.content) == {"model": NANO_BANANA_MODEL, "input": {"prompt": "blue square", "aspect_ratio": "1:1"}, "async": True}
            return httpx.Response(201, json=record(model=NANO_BANANA_MODEL))
        return httpx.Response(200, json=record("completed", model=NANO_BANANA_MODEL,
            data=[{"url": "https://s3.polza.ai/f/123/aig_fixture1.png"}], usage={"cost_rub": 2.90}))
    async def exercise():
        client = PolzaImageMockTransport(httpx.MockTransport(fixture), model=NANO_BANANA_MODEL)
        result = await client.status((await client.submit("blue square")).id)
        assert result.cost_rub == Decimal("2.90")
    asyncio.run(exercise())
    assert requests == ["POST", "GET"]
    with pytest.raises(ValueError, match="STATUS_OR_MODEL_INVALID"):
        parse_image_status(record(), expected_model=NANO_BANANA_MODEL)
    with pytest.raises(ValueError, match="MODEL_INVALID"):
        PolzaImageMockTransport(httpx.MockTransport(fixture), model="not/a-model")


@pytest.mark.parametrize("error", ["timeout", "unexpected_body", "redirect", "oversize", "ambiguous_status"])
def test_failed_dispatch_never_retries(error):
    calls = []

    def mock(request):
        calls.append(request)
        if error == "timeout":
            raise httpx.ReadTimeout("fake")
        if error == "unexpected_body":
            return httpx.Response(201, json={"id": "wrong"})
        if error == "redirect":
            return httpx.Response(307, headers={"location": "https://polza.ai/api/v1/media"})
        if error == "ambiguous_status":
            return httpx.Response(502)
        return httpx.Response(201, content=b"x" * (MAX_RESPONSE_BYTES + 1))

    client = PolzaImageMockTransport(httpx.MockTransport(mock))
    with pytest.raises(PolzaTransportError, match="SUBMIT_OUTCOME_UNKNOWN"):
        asyncio.run(client.submit("blue square"))
    assert [r.method for r in calls] == ["POST"]


@pytest.mark.parametrize("url", [
    "http://s3.polza.ai/f/x", "https://s3.polza.ai.evil.test/f/x", "https://s3.polza.ai@evil.test/f/x",
    "https://s3.polza.ai:444/f/x", "https://s3.polza.ai/a", "https://s3.polza.ai/f/x#fragment",
])
def test_bad_result_origin_or_shape_is_rejected(url):
    with pytest.raises(ValueError, match="RESULT_URL_INVALID"):
        parse_image_status(record("completed", data={"url": url}))


def test_failed_status_unknown_cost_and_conflicting_alias():
    result = parse_image_status(record("failed", error={"message": "opaque"}))
    assert result.result_url is None and result.cost_rub is None
    with pytest.raises(PolzaTransportError, match="COST_CONFLICT"):
        parse_image_status(record("processing", usage={"cost_rub": 1, "cost": 2}))
    with pytest.raises(ValueError, match="ID_MISMATCH"):
        parse_image_status(record(), expected_id="aig_other")


def test_no_real_transport_and_no_invalid_id_or_prompt():
    with pytest.raises(TypeError, match="MOCK_TRANSPORT_REQUIRED"):
        PolzaImageMockTransport(object())
    client = PolzaImageMockTransport(httpx.MockTransport(lambda _: pytest.fail("unexpected request")))
    with pytest.raises(ValueError, match="MEDIA_ID_INVALID"):
        asyncio.run(client.status("../bad"))
    with pytest.raises(ValueError, match="PROMPT_INVALID"):
        asyncio.run(client.submit(" "))


def test_private_client_requires_the_exact_socket_and_never_uses_tcp(monkeypatch):
    synthetic_credential = "pza_" + secrets.token_urlsafe(24)  # Mock transport only.
    from app.integrations import polza_media as m

    calls = []

    def builder(**kwargs):
        assert kwargs == {"uds": m.SOCKET_PATH, "retries": 0, "trust_env": False}

        def mock(request):
            calls.append(request)
            assert request.headers["authorization"] == f"Bearer {synthetic_credential}"
            assert str(request.url) == m.RELAY_ORIGIN + "/media"
            return httpx.Response(201, json=record())
        return httpx.MockTransport(mock)

    monkeypatch.setattr(m.socket, "AF_UNIX", 1, raising=False)
    monkeypatch.setattr(m.httpx, "AsyncHTTPTransport", builder)
    for wrong in ("", "http://example.org", "/tmp/other.sock"):
        monkeypatch.setenv(m.SOCKET_ENV, wrong)
        with pytest.raises(PolzaTransportError, match="RELAY_OFFLINE"):
            m.PolzaImagePrivateTransport(api_key=synthetic_credential)
    monkeypatch.setenv(m.SOCKET_ENV, m.SOCKET_PATH)
    with pytest.raises(PolzaTransportError, match="KEY_REQUIRED"):
        m.PolzaImagePrivateTransport(api_key="stray")
    result = asyncio.run(m.PolzaImagePrivateTransport(api_key=synthetic_credential).submit("one sample"))
    assert result.id == "aig_fixture1" and len(calls) == 1


@pytest.mark.parametrize("reply,expected", [(204, True), (503, False), (302, False), (None, False)])
def test_private_ready_uses_get_without_creds_or_redirect(monkeypatch, reply, expected):
    from app.integrations import polza_media as m

    calls = []

    def builder(*, uds, retries, trust_env):
        assert uds == m.SOCKET_PATH and retries == 0 and trust_env is False

        def mock(request):
            calls.append(request)
            assert request.method == "GET" and request.url.path == "/readyz"
            assert "authorization" not in request.headers
            if reply is None:
                raise httpx.ConnectError("stale socket")
            return httpx.Response(reply, headers={"Location": "https://not-called.invalid"} if reply == 302 else {})

        return httpx.MockTransport(mock)

    monkeypatch.setattr(m.socket, "AF_UNIX", 1, raising=False)
    monkeypatch.setenv(m.SOCKET_ENV, m.SOCKET_PATH)
    monkeypatch.setattr(m.httpx, "AsyncHTTPTransport", builder)
    optional_credential = "pza_" + secrets.token_urlsafe(24)
    transport = m.PolzaImagePrivateTransport(api_key=optional_credential)
    assert asyncio.run(transport.ready()) is expected
    assert len(calls) == 1


@pytest.mark.parametrize("body,want", [
    ({"error": {"code": "RELAY_PROVIDER_PAYMENT_REQUIRED"}}, "RELAY_PROVIDER_PAYMENT_REQUIRED"),
    ({"error": {"code": "not-an-approved-code", "message": "opaque content"}}, "http_rejected"),
    ({"error": "this-is-not-a-code"}, "http_rejected"),
])
def test_private_submit_fault_preserves_only_whitelisted_evidence(monkeypatch, body, want):
    from app.integrations import polza_media as m

    events = []
    def builder(**_):
        def mock(req):
            events.append(req.method)
            return httpx.Response(402, json=body)
        return httpx.MockTransport(mock)

    monkeypatch.setattr(m.socket, "AF_UNIX", 1, raising=False)
    monkeypatch.setenv(m.SOCKET_ENV, m.SOCKET_PATH)
    monkeypatch.setattr(m.httpx, "AsyncHTTPTransport", builder)
    fixture_credential = "pza_" + secrets.token_urlsafe(24)
    transport = m.PolzaImagePrivateTransport(api_key=fixture_credential)
    with pytest.raises(PolzaTransportError) as found:
        asyncio.run(transport.submit("test image"))
    assert m.submit_evidence(found.value) == {"httpStatus": 402, "stage": want}
    assert fixture_credential not in str(found.value)
    assert events == ["POST"]


def test_observed_gen_id_and_single_image_array_are_supported_without_a_new_submit():
    sid = "gen_9876543210123456789"
    attempts = []
    def fixture(req):
        attempts.append((req.method, req.url.path))
        if req.method == "POST":
            return httpx.Response(201, json=record(id=sid))
        assert req.url.path == "/api/v1/media/" + sid
        return httpx.Response(200, json=record("completed", id=sid,
            data=[{"url":"https://s3.polza.ai/f/synthetic.jpg"}], usage={"cost_rub":3}))
    async def verify():
        client = PolzaImageMockTransport(httpx.MockTransport(fixture))
        ack = await client.submit("test image")
        assert ack.id == sid and ack.status == "pending"
        final = await client.status(ack.id)
        assert final.id == sid and final.cost_rub == Decimal("3") and final.result_url.endswith(".jpg")
    asyncio.run(verify())
    assert attempts == [("POST", "/api/v1/media"), ("GET", "/api/v1/media/"+sid)]
    with pytest.raises(ValueError,match="RESULT_URL_INVALID"):
        parse_image_status(record("completed", id=sid, data=[{"url":"https://s3.polza.ai/f/a.jpg"},{"url":"https://s3.polza.ai/f/b.jpg"}]))
