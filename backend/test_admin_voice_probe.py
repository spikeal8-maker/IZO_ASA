
import asyncio
from io import BytesIO

from fastapi import HTTPException, UploadFile
from starlette.datastructures import Headers
import pytest

from app.services import admin_voice_probe as voice


def record(audio=b"fixture"):
    return UploadFile(BytesIO(audio), filename="probe.wav", headers=Headers({"content-type": "audio/wav"}))


def call(file=None, **changes):
    async def default(*args):
        return "local test", {}, "local", "local-model"
    params = dict(provider="polza", language="ru", model="ai-sage/gigaam-v3", polza_confirmed=False,
                  read_secret=lambda key: pytest.fail("unapproved access to key"),
                  config=lambda: {}, transcribe_default=default)
    params.update(changes)
    return asyncio.run(voice.run_voice_preview(file or record(), **params))


def test_unconfirmed_cloud_request_does_not_read_audio_or_key():
    file = record()
    with pytest.raises(HTTPException) as rejection:
        call(file)
    assert (rejection.value.status_code, rejection.value.detail) == (409, "POLZA_ASR_CONFIRM_UPLOAD")
    assert file.file.tell() == 0


def test_unlisted_model_rejected_before_key_or_audio():
    file = record()
    with pytest.raises(HTTPException) as rejection:
        call(file, polza_confirmed=True, model="unknown/model")
    assert rejection.value.status_code == 422 and file.file.tell() == 0


@pytest.mark.parametrize("route", ["local", "qwen", "api", "auto", "configured"])
def test_other_routes_unchanged_and_never_look_up_polza_key(route):
    assert call(provider=route)["text"] == "local test"


def test_preview_only_calls_target_after_confirmation(monkeypatch):
    received = []
    transport = object()
    monkeypatch.setattr(voice.polza_asr, "configured_polza_asr_transport", lambda: transport)

    async def vendor(*, audio, language, model, api_key, transport, timeout_seconds):
        received.append((audio, language, model, transport))
        assert api_key == "pza_synthetic_only"
        return "synthetic transcription"

    monkeypatch.setattr(voice.polza_asr, "request_polza_asr", vendor)
    def read(name):
        assert name == "polza_api_key"
        return "pza_synthetic_only"
    result = call(polza_confirmed=True, read_secret=read)
    assert result["provider"] == "polza" and result["usage"] == {}
    assert result["text"] == "synthetic transcription"
    assert received == [(b"fixture", "ru", "ai-sage/gigaam-v3", transport)]


def test_missing_relay_has_no_fallback(monkeypatch):
    monkeypatch.delenv("POLZA_ASR_PRIVATE_SOCKET", raising=False)
    assert not voice.polza_voice_preview_status(lambda name: pytest.fail("key consulted without relay"))["ready"]
    with pytest.raises(HTTPException) as rejection:
        call(polza_confirmed=True)
    assert (rejection.value.status_code, rejection.value.detail) == (503, "POLZA_ASR_NOT_CONFIGURED")


def test_app_route_rejects_unauthenticated_and_unconfirmed(monkeypatch):
    from fastapi.testclient import TestClient
    import main

    def denied(request):
        raise HTTPException(401, "no session")

    monkeypatch.setattr(main, "require_trusted_admin", denied)
    path = "/api/admin/assistants/voice-test?provider=polza&polza_model=ai-sage%2Fgigaam-v3"
    files = {"file": ("sample.wav", b"fixture", "audio/wav")}
    browser = TestClient(main.app)
    assert browser.post(path, files=files).status_code == 401
    monkeypatch.setattr(main, "require_trusted_admin", lambda request: {"internal_user_id": "test-admin"})
    reply = browser.post(path, files=files)
    assert reply.status_code == 409 and reply.json()["detail"] == "POLZA_ASR_CONFIRM_UPLOAD"
