"""COMFY-SOURCE-REGISTRY-001 follow-up: canonical private-bridge probe shape.

Measured production contract (1Panel 50ceac5): the canonical normalized
/object_info returns precisely empty objects for all nine probe nodes, and the
exact pinned 4B assets live in the separate read-only /flux_klein/models list.
The probe must accept exactly that shape via two credential-free GETs and keep
failing closed for everything else: no blanket fallback, no POSTs, no redirects.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.services import comfyui_source_settings as svc

GREEN_PAYLOAD_LABEL = "Школьный ComfyUI"
GREEN_ORIGIN = "http://10.20.30.40:8188"
ENTRY = svc.ComfyUISource(id="school-4070", label=GREEN_PAYLOAD_LABEL, base_url=GREEN_ORIGIN)
CANONICAL_MODELS = {
    "diffusion_models": ["flux-2-klein-4b-fp8.safetensors"],
    "text_encoders": ["qwen_3_4b.safetensors"],
    "vaes": ["flux2-vae.safetensors"],
}


@pytest.fixture(autouse=True)
def _clean_probe_cache():
    svc.clear_probe_cache()
    yield
    svc.clear_probe_cache()


def canonical_object_info() -> dict:
    """The measured canonical payload: empty objects for every probe node."""
    return {name: {} for name in svc.NATIVE_T2I_NODE_CLASSES}


def probe_canonical(*, object_info_payload=None, models=None, models_status=200,
                    redirect=False, outage=False, record=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if record is not None:
            record.append((request.method, request.url.path))
        if outage:
            raise httpx.ConnectError("connection refused", request=request)
        if redirect:
            return httpx.Response(302, headers={"location": "http://elsewhere.invalid/x"})
        if request.url.path == "/object_info":
            return httpx.Response(200, json=object_info_payload if object_info_payload is not None
                                  else canonical_object_info())
        if request.url.path == "/flux_klein/models":
            return httpx.Response(models_status, json=CANONICAL_MODELS if models is None else models)
        return httpx.Response(404, json={})

    return asyncio.run(svc.probe_source(ENTRY, transport=httpx.MockTransport(handler)))


def test_probe_accepts_measured_canonical_shape_with_two_gets_only():
    calls: list = []
    result = probe_canonical(record=calls)
    assert result["ok"] is True and "канонический мост" in result["detail"]
    assert calls == [("GET", "/object_info"), ("GET", "/flux_klein/models")]
    assert svc.probe_is_fresh("school-4070", GREEN_ORIGIN)


def test_probe_canonical_tolerates_extra_bridge_keys_but_not_list_drift():
    result = probe_canonical(models={**CANONICAL_MODELS, "loras": []})
    assert result["ok"] is True


@pytest.mark.parametrize("models", [
    {},
    {"diffusion_models": ["flux-2-klein-9b.safetensors"], "text_encoders": ["qwen_3_4b.safetensors"], "vaes": ["flux2-vae.safetensors"]},
    {"diffusion_models": ["flux-2-klein-4b-fp8.safetensors"], "text_encoders": ["qwen_3_8b.safetensors"], "vaes": ["flux2-vae.safetensors"]},
    {"diffusion_models": ["flux-2-klein-4b-fp8.safetensors"], "text_encoders": ["qwen_3_4b.safetensors"]},
    {"diffusion_models": ["flux-2-klein-4b-fp8.safetensors", "extra.safetensors"], "text_encoders": ["qwen_3_4b.safetensors"], "vaes": ["flux2-vae.safetensors"]},
    [],
])
def test_probe_canonical_rejects_incomplete_or_mismatched_lists(models):
    result = probe_canonical(models=models)
    assert result["ok"] is False
    assert "не совпадает" in result["detail"] and "утверждённым комплект" in result["detail"]
    assert not svc.probe_is_fresh("school-4070", GREEN_ORIGIN)


@pytest.mark.parametrize("options,expected", [
    ({"redirect": True}, "перенаправляет"),
    ({"models_status": 500}, "HTTP 500"),
    ({"outage": True}, "не отвечает"),
])
def test_probe_canonical_second_get_failures_stay_closed(options, expected):
    result = probe_canonical(**options)
    assert result["ok"] is False and expected in result["detail"]
    assert not svc.probe_is_fresh("school-4070", GREEN_ORIGIN)


def test_probe_canonical_non_json_second_response_fails():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/object_info":
            return httpx.Response(200, json=canonical_object_info())
        return httpx.Response(200, text="<html>bridge</html>")

    result = asyncio.run(svc.probe_source(ENTRY, transport=httpx.MockTransport(handler)))
    assert result["ok"] is False and "не-JSON" in result["detail"]


def test_probe_never_falls_back_for_unrecognized_loader_shapes():
    # One loader empty, the others present but without approved assets: NOT the
    # recognized canonical shape, so /flux_klein/models must never be consulted.
    payload = canonical_object_info()
    payload["CLIPLoader"] = {"input": {"required": {"clip_name": [["other.safetensors"]]}}}
    payload["VAELoader"] = {"input": {"required": {"vae_name": [["ae.safetensors"]]}}}
    calls: list = []
    result = probe_canonical(object_info_payload=payload, record=calls)
    assert result["ok"] is False
    assert calls == [("GET", "/object_info")]
    assert not svc.probe_is_fresh("school-4070", GREEN_ORIGIN)


def test_probe_native_direct_shape_never_touches_flux_klein_models():
    payload = canonical_object_info()
    payload["UNETLoader"] = {"input": {"required": {"unet_name": [[svc.APPROVED_UNET]]}}}
    payload["CLIPLoader"] = {"input": {"required": {"clip_name": [["qwen_3_4b.safetensors"]]}}}
    payload["VAELoader"] = {"input": {"required": {"vae_name": [[svc.APPROVED_VAE]]}}}
    calls: list = []
    result = probe_canonical(object_info_payload=payload, record=calls)
    assert result["ok"] is True and "канонический мост" not in result["detail"]
    assert calls == [("GET", "/object_info")]


def test_probe_client_contract_disables_env_proxies_and_redirects(monkeypatch):
    seen: list = []
    real_client = httpx.AsyncClient

    def factory(**kwargs):
        seen.append(kwargs)
        return real_client(**kwargs)

    monkeypatch.setattr(svc.httpx, "AsyncClient", factory)
    result = probe_canonical()
    assert result["ok"] is True
    assert len(seen) == 2
    assert all(client["trust_env"] is False and client["follow_redirects"] is False for client in seen)