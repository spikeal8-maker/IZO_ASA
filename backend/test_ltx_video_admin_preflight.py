from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import httpx
import pytest

from app.services.ltx_video import ComfyLtxClient, admin_runtime_status, build_ltx_prompt, resolve_local_ltx_profile

WORKFLOW = Path(__file__).parent / "workflows" / "ltx23_t2v_api.json"
Q3 = "local/ltx-2.3-fast-q3"
Q4 = "local/ltx-2.3-standard-q4"


def fixture_metadata(profile_id):
    profile = resolve_local_ltx_profile(profile_id)
    graph = build_ltx_prompt(WORKFLOW, profile=profile, text="probe", duration=2, filename_prefix="test")
    metadata = {node["class_type"]: {"input": {"required": {}, "optional": {}}} for node in graph.values()}
    for node in graph.values():
        for key in ("unet_name", "clip_name1", "clip_name2", "vae_name"):
            value = node.get("inputs", {}).get(key)
            if isinstance(value, str):
                optional = key == "clip_name2"
                group = metadata[node["class_type"]]["input"]["optional" if optional else "required"]
                group[key] = ["COMBO", {"options": [value]}] if optional else [[value], {}]
    return metadata


@pytest.fixture
def serve(monkeypatch):
    make_client = httpx.AsyncClient
    calls = []

    def setup(metadata, *, error=False, redirect=False, devices=None):
        def answer(request):
            calls.append((request.method, request.url.host, request.url.path))
            if request.url.path.endswith("/system_stats"):
                if error:
                    return httpx.Response(502, text="raw-private-gateway-error")
                default = [{"name": "Fixture GPU", "type": "cuda", "vram_total": 12000}]
                return httpx.Response(200, json={"devices": default if devices is None else devices})
            if request.url.path.endswith("/object_info"):
                if redirect:
                    return httpx.Response(302, headers={"location": "https://not-called.example"})
                return httpx.Response(200, json=metadata)
            pytest.fail(f"unexpected outbound operation: {request.method} {request.url.path}")

        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: make_client(transport=httpx.MockTransport(answer), **kw))
        return calls

    return setup


def status(profile, *, server=True, admin=True):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE jobs (id TEXT,status TEXT,progress INTEGER,created_at TEXT,provider TEXT)")
    try:
        # Stored legacy addresses may have credentials. Keep them out of the admin response.
        return asyncio.run(admin_runtime_status(
            client=ComfyLtxClient("http://user:dummy@video-test.invalid:8190/prefix"),
            server_enabled=server, settings_enabled=admin, profile_model_id=profile,
            open_db=lambda: db, workflow_path=WORKFLOW,
        ))["video"]
    finally:
        db.close()


@pytest.mark.parametrize(("server", "admin"), [(True, True), (False, True), (True, False)])
def test_admin_reports_effective_flags_independently_of_dependencies(serve, server, admin):
    calls = serve(fixture_metadata(Q4))
    video = status(Q4, server=server, admin=admin)
    assert video["ready"] and video["workflow"]["ok"]
    assert video["server_enabled"] is server and video["settings_enabled"] is admin
    assert video["enabled"] is (server and admin)
    assert video["all_ready"] is (server and admin)
    assert video["profile"] == Q4 and video["gpu"] == "Fixture GPU"
    assert video["base_url"] == "http://video-test.invalid:8190"
    assert calls == [
        ("GET", "video-test.invalid", "/prefix/system_stats"), ("GET", "video-test.invalid", "/prefix/object_info"),
    ]


@pytest.mark.parametrize(("wanted", "supplied", "variant"), [(Q4, Q3, "Q4"), (Q3, Q4, "Q3")])
def test_weight_in_wrong_profile_or_loader_cannot_certify_readiness(serve, wanted, supplied, variant):
    metadata = fixture_metadata(supplied)
    metadata["FakeOtherLoader"] = fixture_metadata(wanted)["UnetLoaderGGUF"]
    calls = serve(metadata)
    video = status(wanted)
    assert video["ready"] and not video["all_ready"] and video["workflow"]["code"] == "dependencies"
    assert video["workflow"]["missing_models"] == [f"ltx-2.3-22b-distilled-1.1-{variant}_K_M.gguf"]
    assert len(calls) == 2


def test_empty_provider_loader_spec_cannot_certify_readiness(serve):
    metadata = fixture_metadata(Q4)
    metadata["UnetLoaderGGUF"] = {}
    serve(metadata)
    video = status(Q4)
    assert not video["all_ready"] and video["workflow"]["code"] == "dependencies"
    assert video["workflow"]["unverified_models"] == ["ltx-2.3-22b-distilled-1.1-Q4_K_M.gguf"]


def test_missing_loader_lists_its_models_as_unverified(serve):
    metadata = fixture_metadata(Q3)
    del metadata["DualCLIPLoaderGGUF"]
    serve(metadata)
    video = status(Q3)
    assert video["workflow"]["missing_nodes"] == ["DualCLIPLoaderGGUF"]
    assert not video["workflow"]["missing_models"]
    assert len(video["workflow"]["unverified_models"]) == 2


def test_gateway_error_is_not_exposed_and_does_not_read_metadata(serve):
    calls = serve({}, error=True)
    video = status(Q3)
    assert not video["ready"] and video["workflow"]["code"] == "gpu_unavailable"
    assert not video["all_ready"] and "raw-private-gateway-error" not in repr(video)
    assert len(calls) == 1


@pytest.mark.parametrize("redirect", [True, False])
def test_bad_object_info_is_distinct_from_missing_assets_and_never_redirects(serve, redirect):
    calls = serve(["invalid-shape"], redirect=redirect)
    video = status(Q3)
    assert video["ready"] and not video["all_ready"]
    assert video["workflow"]["code"] == "metadata_unavailable"
    assert not video["workflow"]["missing_models"] and len(calls) == 2


@pytest.mark.parametrize("devices", [[{}], ["invalid"], {"type": "cuda"}, [{"name": "CPU", "type": " cpu "}]])
def test_malformed_gpu_metadata_never_certifies_readiness(serve, devices):
    calls = serve(fixture_metadata(Q3), devices=devices)
    video = status(Q3)
    assert not video["ready"] and not video["all_ready"] and video["gpu"] is None
    assert video["workflow"]["code"] == "gpu_unavailable" and len(calls) == 1
