"""COMFY-SOURCE-REGISTRY-001: registry, read-only probe and idle-gated activation."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from app.api.routers.comfyui_source import ComfyUISourceDependencies, create_comfyui_source_router
from app.services import comfyui_source_settings as svc

GREEN_PAYLOAD_LABEL = "Школьный ComfyUI"
GREEN_ADDRESS = "10.20.30.40:8188"
GREEN_ORIGIN = "http://10.20.30.40:8188"


@pytest.fixture(autouse=True)
def _clean_probe_cache():
    svc.clear_probe_cache()
    yield
    svc.clear_probe_cache()


@pytest.fixture()
def registry(monkeypatch):
    entries = [
        {"id": "school-4070", "label": GREEN_PAYLOAD_LABEL, "baseUrl": GREEN_ORIGIN},
        {"id": "lab-cpu", "label": "Лабораторный ComfyUI", "baseUrl": "http://192.168.4.9:8188"},
    ]
    monkeypatch.setenv(svc.REGISTRY_ENV, json.dumps(entries))
    return entries


@pytest.fixture()
def db_path(tmp_path):
    path = tmp_path / "source_settings.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE admin_settings (key TEXT PRIMARY KEY, value_json TEXT, updated_at TEXT);
        CREATE TABLE jobs (id TEXT PRIMARY KEY, status TEXT);
        CREATE TABLE audit_logs (
            id TEXT PRIMARY KEY, actor_internal_user_id TEXT, target_internal_user_id TEXT,
            action TEXT, entity_type TEXT, entity_id TEXT, before_json TEXT, after_json TEXT,
            ip_address TEXT, user_agent_hash TEXT, created_at TEXT
        );
        """
    )
    conn.commit()
    conn.close()
    return path


def make_db(path):
    def db():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn

    return db


def saved_row(db):
    with db() as conn:
        row = conn.execute("SELECT value_json FROM admin_settings WHERE key = ?", (svc.SETTINGS_KEY,)).fetchone()
    return json.loads(row["value_json"]) if row else None


def object_info(*, nodes=None, unet=("flux-2-klein-4b-fp8.safetensors", "other.safetensors"),
                clip=("qwen_3_4b.safetensors",), vae=("flux2-vae.safetensors",), clip_props=True):
    payload = {name: {} for name in (nodes if nodes is not None else svc.NATIVE_T2I_NODE_CLASSES)}
    payload["UNETLoader"] = {"input": {"required": {"unet_name": [list(unet)]}}}
    clip_entry: list = [list(clip)]
    if clip_props:
        clip_entry.append({"default": clip[0] if clip else ""})
    payload["CLIPLoader"] = {"input": {"required": {"clip_name": clip_entry}}}
    payload["VAELoader"] = {"input": {"required": {"vae_name": [list(vae)]}}}
    return payload


def transport_for(payload: dict, *, status: int = 200, redirect: bool = False):
    def handler(request: httpx.Request) -> httpx.Response:
        if redirect:
            return httpx.Response(302, headers={"location": "http://elsewhere.invalid/x"})
        return httpx.Response(status, json=payload)
    return httpx.MockTransport(handler)


GREEN_ENTRY = svc.ComfyUISource(id="school-4070", label=GREEN_PAYLOAD_LABEL, base_url=GREEN_ORIGIN)


def probe_green(**kwargs):
    return asyncio.run(svc.probe_source(GREEN_ENTRY, transport=transport_for(object_info(), **kwargs)))


def test_registry_loads_enrolled_sources_and_normalizes_default_port(monkeypatch):
    monkeypatch.setenv(svc.REGISTRY_ENV, json.dumps([
        {"id": "a1", "label": "A", "baseUrl": "http://10.0.0.1:80"},
        {"id": "b2", "label": "B", "baseUrl": "HTTPS://Localhost:8443"},
    ]))
    entries, error = svc.load_registry()
    assert error is None
    assert [(item.id, item.base_url) for item in entries] == [("a1", "http://10.0.0.1"), ("b2", "https://localhost:8443")]


def test_registry_missing_is_reported_in_russian(monkeypatch):
    monkeypatch.delenv(svc.REGISTRY_ENV, raising=False)
    entries, error = svc.load_registry()
    assert entries == []
    assert svc.REGISTRY_ENV in error and "не настроен" in error


@pytest.mark.parametrize("raw", [
    "{not json",
    "{}",
    "[]",
    json.dumps([{"id": "dup", "label": "A", "baseUrl": "http://127.0.0.1:8188"},
                {"id": "dup", "label": "B", "baseUrl": "http://127.0.0.1:8189"}]),
    json.dumps([{"id": "pub", "label": "A", "baseUrl": "http://8.8.8.8:8188"}]),
    json.dumps([{"id": "meta", "label": "A", "baseUrl": "http://169.254.169.254:8188"}]),
    json.dumps([{"id": "cred", "label": "A", "baseUrl": "http://user:pass@127.0.0.1:8188"}]),
    json.dumps([{"id": "path", "label": "A", "baseUrl": "http://127.0.0.1:8188/comfy"}]),
    json.dumps([{"id": "query", "label": "A", "baseUrl": "http://127.0.0.1:8188/?x=1"}]),
    json.dumps([{"id": "frag", "label": "A", "baseUrl": "http://127.0.0.1:8188/#x"}]),
    json.dumps([{"id": "ftp", "label": "A", "baseUrl": "ftp://127.0.0.1:8188"}]),
    json.dumps([{"id": "dns", "label": "A", "baseUrl": "http://comfy.example.com:8188"}]),
    json.dumps([{"id": "Bad_ID", "label": "A", "baseUrl": "http://127.0.0.1:8188"}]),
    json.dumps([{"id": "nolabel", "label": "  ", "baseUrl": "http://127.0.0.1:8188"}]),
    json.dumps([{"id": "same1", "label": "A", "baseUrl": "http://127.0.0.1:8188"},
                {"id": "same2", "label": "A", "baseUrl": "http://127.0.0.1:8188"}]),
])
def test_registry_rejects_bad_configs(monkeypatch, raw):
    monkeypatch.setenv(svc.REGISTRY_ENV, raw)
    entries, error = svc.load_registry()
    assert entries == []
    assert error and "реестр источников comfyui" in error.lower()


@pytest.mark.parametrize("base", ["http://127.0.0.1:8188", "http://10.1.2.3:8188",
                                  "http://172.16.0.9:8188", "http://192.168.0.9:8188", "http://localhost:8188"])
def test_registry_allows_private_targets(monkeypatch, base):
    monkeypatch.setenv(svc.REGISTRY_ENV, json.dumps([{"id": "ok1", "label": "A", "baseUrl": base}]))
    entries, error = svc.load_registry()
    assert error is None and entries[0].base_url == base


def test_resolve_accepts_label_plus_address_with_or_without_scheme(registry):
    entries, _ = svc.load_registry()
    assert svc.resolve_source(entries, f" {GREEN_PAYLOAD_LABEL} ", GREEN_ADDRESS).id == "school-4070"
    assert svc.resolve_source(entries, GREEN_PAYLOAD_LABEL, f"http://{GREEN_ADDRESS}").id == "school-4070"


@pytest.mark.parametrize("label,address", [
    ("Неизвестный", GREEN_ADDRESS),
    (GREEN_PAYLOAD_LABEL, "10.20.30.99:8188"),
    (GREEN_PAYLOAD_LABEL, "https://8.8.8.8:8188"),
    (GREEN_PAYLOAD_LABEL, "это не адрес"),
    (GREEN_PAYLOAD_LABEL, ""),
    ("", GREEN_ADDRESS),
])
def test_resolve_rejects_unenrolled_or_malformed_input(registry, label, address):
    entries, _ = svc.load_registry()
    with pytest.raises(svc.ComfyUISourceError) as excinfo:
        svc.resolve_source(entries, label, address)
    assert excinfo.value.status == 400
    assert "не зарегистрирован" in excinfo.value.detail or "Некорректный адрес" in excinfo.value.detail


def test_resolve_never_dispatches_outbound(monkeypatch, registry):
    def exploded(*args, **kwargs):
        raise AssertionError("resolve_source must not touch the network")

    monkeypatch.setattr(svc.httpx, "AsyncClient", exploded)
    entries, _ = svc.load_registry()
    with pytest.raises(svc.ComfyUISourceError):
        svc.resolve_source(entries, "Неизвестный", "8.8.8.8:8188")


def test_probe_green_with_single_and_double_slot_enums():
    result = probe_green()
    assert result["ok"] is True
    assert "подтверждены" in result["detail"]
    assert svc.probe_is_fresh("school-4070", GREEN_ORIGIN)


def test_probe_requires_native_node_classes():
    payload = object_info(nodes={"UNETLoader": {}, "CLIPLoader": {}, "VAELoader": {}})
    result = asyncio.run(svc.probe_source(GREEN_ENTRY, transport=transport_for(payload)))
    assert result["ok"] is False
    assert "нативных узлов" in result["detail"] and "KSampler" in result["detail"]
    assert not svc.probe_is_fresh("school-4070", GREEN_ORIGIN)


@pytest.mark.parametrize("kwargs,expected", [
    ({"unet": ("flux-2-klein-9b.safetensors",)}, "flux-2-klein-4b-fp8.safetensors"),
    ({"clip": ("qwen_3_8b.safetensors",)}, "qwen_3_4b"),
    ({"vae": ("ae.safetensors",)}, "flux2-vae.safetensors"),
])
def test_probe_requires_exact_4b_assets(kwargs, expected):
    result = asyncio.run(svc.probe_source(GREEN_ENTRY, transport=transport_for(object_info(**kwargs))))
    assert result["ok"] is False
    assert expected in result["detail"]


def test_probe_rejects_redirect_http_error_and_outage():
    entry = svc.ComfyUISource(id="school-4070", label=GREEN_PAYLOAD_LABEL, base_url=GREEN_ORIGIN)
    redirected = asyncio.run(svc.probe_source(entry, transport=transport_for({}, redirect=True)))
    assert redirected["ok"] is False and "перенаправляет" in redirected["detail"]
    failed = asyncio.run(svc.probe_source(entry, transport=transport_for({}, status=500)))
    assert failed["ok"] is False and "HTTP 500" in failed["detail"]

    def outage(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    down = asyncio.run(svc.probe_source(entry, transport=httpx.MockTransport(outage)))
    assert down["ok"] is False and "не отвечает" in down["detail"]


def test_probe_cache_expires_and_follows_rebound_url():
    assert probe_green()["ok"] is True
    assert svc.probe_is_fresh("school-4070", GREEN_ORIGIN)
    svc._PROBE_CACHE["school-4070"] = (time.monotonic() - 1, GREEN_ORIGIN)
    assert not svc.probe_is_fresh("school-4070", GREEN_ORIGIN)
    probe_green()
    assert not svc.probe_is_fresh("school-4070", "http://127.0.0.1:9")
    assert svc.probe_state("school-4070")["sourceId"] == "school-4070"


def _audit_into_db(conn, action, **kwargs):
    """Stand-in for main.record_audit_log: proves the audit row joins the same transaction."""
    conn.execute(
        "INSERT INTO audit_logs (id, actor_internal_user_id, action, entity_type, entity_id, before_json, after_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            f"audit-{action}-{kwargs.get('after', {}).get('revision', 0)}",
            kwargs.get("actor_internal_user_id"),
            action,
            kwargs.get("entity_type", "system"),
            kwargs.get("entity_id"),
            json.dumps(kwargs.get("before"), ensure_ascii=False) if kwargs.get("before") is not None else None,
            json.dumps(kwargs.get("after"), ensure_ascii=False) if kwargs.get("after") is not None else None,
            time.strftime("%Y-%m-%dT%H:%M:%S"),
        ),
    )


def _activate(db, audits, *, revision=0, label=GREEN_PAYLOAD_LABEL, address=GREEN_ADDRESS, applied=None, audit_fn=None):
    entries, _ = svc.load_registry()

    def audit(conn, action, **kwargs):
        audits.append((action, kwargs))
        (audit_fn or _audit_into_db)(conn, action, **kwargs)

    return svc.activate(
        db, entries=entries, label=label, address=address, revision=revision,
        actor_internal_user_id="admin-1", audit=audit,
        apply_base_url=(applied if applied is not None else (lambda url: None)),
        current_base_url=lambda: "http://127.0.0.1:8188",
    )


def test_activate_persists_settings_and_audit_atomically(registry, db_path):
    db = make_db(db_path)
    audits: list = []
    probe_green()
    payload = _activate(db, audits)
    assert payload["revision"] == 1 and payload["previous"] is None
    row = saved_row(db)
    assert row["sourceId"] == "school-4070" and row["baseUrl"] == GREEN_ORIGIN
    with db() as conn:
        logged = conn.execute("SELECT action, actor_internal_user_id, after_json FROM audit_logs").fetchall()
    assert [item["action"] for item in logged] == ["admin_comfyui_source_activate"]
    assert logged[0]["actor_internal_user_id"] == "admin-1"
    assert json.loads(logged[0]["after_json"])["sourceId"] == "school-4070"
    assert audits and audits[0][0] == "admin_comfyui_source_activate"


def test_activate_requires_fresh_probe_of_same_source(registry, db_path):
    db = make_db(db_path)
    audits: list = []
    with pytest.raises(svc.ComfyUISourceError) as excinfo:
        _activate(db, audits)
    assert excinfo.value.status == 409 and "проверку" in excinfo.value.detail
    assert saved_row(db) is None and audits == []
    probe_green()
    svc._PROBE_CACHE["school-4070"] = (time.monotonic() - 1, "http://127.0.0.1:9")
    with pytest.raises(svc.ComfyUISourceError):
        _activate(db, audits)


def test_activate_refuses_while_jobs_are_active(registry, db_path):
    db = make_db(db_path)
    audits: list = []
    probe_green()
    with db() as conn:
        conn.execute("INSERT INTO jobs (id, status) VALUES ('job-1', 'running')")
        conn.commit()
    with pytest.raises(svc.ComfyUISourceError) as excinfo:
        _activate(db, audits)
    assert excinfo.value.status == 409 and "активные задачи" in excinfo.value.detail
    assert saved_row(db) is None
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM audit_logs").fetchone()["n"] == 0
    with db() as conn:
        conn.execute("UPDATE jobs SET status = 'completed' WHERE id = 'job-1'")
        conn.commit()
    assert _activate(db, audits)["revision"] == 1


@pytest.mark.parametrize("status", ["queued", "submitting", "in_progress", "some_future_status"])
def test_idle_gate_is_fail_closed_for_every_nonterminal_status(registry, db_path, status):
    db = make_db(db_path)
    probe_green()
    with db() as conn:
        conn.execute("INSERT INTO jobs (id, status) VALUES ('job-x', ?)", (status,))
        conn.commit()
    with pytest.raises(svc.ComfyUISourceError) as excinfo:
        _activate(db, [])
    assert excinfo.value.status == 409
    assert saved_row(db) is None


def test_activate_rebinds_dispatch_inside_the_transaction(registry, db_path):
    db = make_db(db_path)
    applied: list[str] = []
    probe_green()
    _activate(db, [], applied=applied.append)
    assert applied == [GREEN_ORIGIN]
    assert saved_row(db)["baseUrl"] == GREEN_ORIGIN


def test_admission_during_activation_serializes_on_the_write_lock(registry, db_path):
    """A jobs-row admission racing the switch blocks on BEGIN IMMEDIATE and lands after COMMIT."""
    db = make_db(db_path)
    probe_green()
    inside_tx = threading.Event()
    release_tx = threading.Event()

    def slow_audit(conn, action, **kwargs):
        inside_tx.set()
        release_tx.wait(10)
        _audit_into_db(conn, action, **kwargs)

    activator = threading.Thread(target=lambda: _activate(db, [], audit_fn=slow_audit))
    activator.start()
    assert inside_tx.wait(5)
    admitted = threading.Event()

    def admission():
        with db() as conn:
            conn.execute("INSERT INTO jobs (id, status) VALUES ('job-during', 'queued')")
            conn.commit()
        admitted.set()

    worker = threading.Thread(target=admission)
    worker.start()
    assert not admitted.wait(0.5), "admission must block while activation holds the write lock"
    release_tx.set()
    activator.join(10)
    worker.join(10)
    assert admitted.is_set() and saved_row(db)["revision"] == 1
    probe_green()
    with pytest.raises(svc.ComfyUISourceError):
        _activate(db, [], revision=1)


def test_activate_rejected_on_multiworker_topology(registry, db_path, monkeypatch):
    db = make_db(db_path)
    probe_green()
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    with pytest.raises(svc.ComfyUISourceError) as excinfo:
        _activate(db, [])
    assert excinfo.value.status == 503 and "многопроцессное" in excinfo.value.detail
    assert saved_row(db) is None


def test_activate_rejects_stale_revision_and_keeps_previous(registry, db_path):
    db = make_db(db_path)
    audits: list = []
    probe_green()
    _activate(db, audits, revision=0)
    with pytest.raises(svc.ComfyUISourceError) as excinfo:
        _activate(db, audits, revision=0)
    assert excinfo.value.status == 409 and "устарела" in excinfo.value.detail
    probe_green()
    second = _activate(db, audits, revision=1)
    assert second["revision"] == 2
    assert second["previous"]["sourceId"] == "school-4070" and second["previous"]["revision"] == 1


def test_activate_unknown_source_is_actionable(registry, db_path):
    db = make_db(db_path)
    audits: list = []
    probe_green()
    with pytest.raises(svc.ComfyUISourceError) as excinfo:
        _activate(db, audits, label="Чужой", address="10.99.99.99:8188")
    assert excinfo.value.status == 400 and "не зарегистрирован" in excinfo.value.detail


def test_status_reports_deployment_default_then_saved(registry, db_path):
    db = make_db(db_path)
    status = svc.compute_status(db=db, runtime_base_url="http://127.0.0.1:8188")
    assert status["registryConfigured"] is True
    assert status["active"]["isDeploymentDefault"] is True
    assert status["active"]["baseUrl"] == "http://127.0.0.1:8188"
    assert status["revision"] == 0
    probe_green()
    _activate(db, [])
    status = svc.compute_status(db=db, runtime_base_url=GREEN_ORIGIN)
    assert status["active"]["sourceId"] == "school-4070"
    assert status["active"]["isDeploymentDefault"] is False
    assert status["revision"] == 1


def test_status_flags_saved_source_that_left_the_registry(registry, db_path, monkeypatch):
    db = make_db(db_path)
    probe_green()
    _activate(db, [])
    monkeypatch.setenv(svc.REGISTRY_ENV, json.dumps([{"id": "other", "label": "Другой", "baseUrl": "http://127.0.0.1:8188"}]))
    status = svc.compute_status(db=db, runtime_base_url="http://127.0.0.1:8188")
    assert status["active"]["isDeploymentDefault"] is True
    assert status["active"]["savedSourceUnenrolled"] is True


@pytest.mark.parametrize("retained_id", [False, True])
def test_startup_applies_only_enrolled_saved_source(registry, db_path, retained_id):
    db = make_db(db_path)
    applied: list[str] = []
    assert svc.apply_saved_comfyui_source_at_startup(db, applied.append) is None
    probe_green()
    _activate(db, [])
    assert svc.apply_saved_comfyui_source_at_startup(db, applied.append) is not None
    assert applied == [GREEN_ORIGIN]
    applied.clear()
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(svc.REGISTRY_ENV, json.dumps([{"id": saved_row(db)["sourceId"] if retained_id else "other", "label": "Другой", "baseUrl": "http://127.0.0.1:8188"}]))
        assert svc.apply_saved_comfyui_source_at_startup(db, applied.append) is None
    assert applied == []

def _router_client(db_path, *, admin=True, payload=None):
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(str(request.url))
        return httpx.Response(200, json=payload if payload is not None else object_info())

    def require_admin(request: Request):
        if not admin:
            raise HTTPException(401, "Требуется админ.")
        return {"internal_user_id": "admin-1"}

    deps = ComfyUISourceDependencies(
        db=make_db(db_path), require_admin=require_admin,
        audit=lambda conn, action, **kwargs: None,
        get_base_url=lambda: "http://127.0.0.1:8188",
        apply_base_url=lambda url: applied.append(url),
        probe_transport=httpx.MockTransport(handler),
    )
    applied: list[str] = []
    app = FastAPI()
    app.include_router(create_comfyui_source_router(deps))
    return TestClient(app), hits, applied


def test_router_status_test_and_activate_flow(registry, db_path):
    client, hits, applied = _router_client(db_path)
    status = client.get("/api/admin/comfyui-source/status")
    assert status.status_code == 200
    body = status.json()
    assert body["registryConfigured"] is True and len(body["sources"]) == 2
    tested = client.post("/api/admin/comfyui-source/test", json={"label": GREEN_PAYLOAD_LABEL, "address": GREEN_ADDRESS})
    assert tested.status_code == 200 and tested.json()["ok"] is True
    assert hits and all(url.startswith(GREEN_ORIGIN) for url in hits)
    activated = client.post("/api/admin/comfyui-source/activate",
                            json={"label": GREEN_PAYLOAD_LABEL, "address": GREEN_ADDRESS, "revision": 0})
    assert activated.status_code == 200 and activated.json()["ok"] is True
    assert applied == [GREEN_ORIGIN]
    assert saved_row(make_db(db_path))["sourceId"] == "school-4070"


def test_router_unknown_input_never_reaches_the_source(registry, db_path):
    client, hits, _ = _router_client(db_path)
    public = client.post("/api/admin/comfyui-source/test", json={"label": "Чужой", "address": "8.8.8.8:8188"})
    assert public.status_code == 400 and "Некорректный адрес" in public.json()["detail"]
    unenrolled = client.post("/api/admin/comfyui-source/test", json={"label": "Чужой", "address": "10.99.99.99:8188"})
    assert unenrolled.status_code == 400 and "не зарегистрирован" in unenrolled.json()["detail"]
    assert hits == []


def test_router_requires_admin(registry, db_path):
    client, _, _ = _router_client(db_path, admin=False)
    assert client.get("/api/admin/comfyui-source/status").status_code == 401
    assert client.post("/api/admin/comfyui-source/test", json={"label": "A", "address": "127.0.0.1:8188"}).status_code == 401
