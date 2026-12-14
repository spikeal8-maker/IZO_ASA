"""Real admin FastAPI/SQLite publication tests; no provider/network or keys."""

import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from backend.app.api.routers.polza_admin import create_polza_admin_router
from backend.app.services.polza_catalog import CATALOG_SETTINGS_KEY
from backend.app.services.polza_retail_admin import RETAIL_SETTINGS_KEY

PATH = "/api/admin/polza/retail"
MODEL = "polza:deepseek/chat"
OTHER = "polza:qwen/model"
BASE = {"enabled": True, "plans": ["mini"], "retailInRub": "15.0", "retailOutRub": "25.0",
        "creditRub": "0.00000010", "maxInputTokens": 1000, "maxOutputTokens": 500, "maxReserveMilli": 1_000_000_000}


def catalog_row(model):
    return {"id": model, "upstreamId": model.removeprefix("polza:"), "name": model, "provider": "polza",
            "modelType": "chat", "inputPerMillionRub": "10.0", "outputPerMillionRub": "20.0",
            "currency": "RUB", "pricingVerified": True, "pricingConditional": False, "quotedUnits": None}


@pytest.fixture
def admin(tmp_path, monkeypatch):
    monkeypatch.setenv("POLZA_CHAT_RELAY_MODELS", "deepseek/chat,qwen/model")
    def db():
        return sqlite3.connect(tmp_path / "admin.sqlite")
    with db() as c:
        c.executescript("CREATE TABLE admin_settings(key TEXT PRIMARY KEY,value_json TEXT,updated_at TEXT); "
                        "CREATE TABLE audit(data TEXT)")
    def catalog(rows):
        value = {"revision": 1, "fetchedAt": "2026-12-10T00:00:00Z", "lastError": None, "rows": rows}
        with db() as c:
            c.execute("INSERT OR REPLACE INTO admin_settings VALUES (?,?,?)", (CATALOG_SETTINGS_KEY,json.dumps(value),"fixture"))
    catalog([catalog_row(MODEL), catalog_row(OTHER)])
    def auth(req: Request):
        if req.headers.get("authorization") != "Test admin":
            raise HTTPException(403, "ADMIN_REQUIRED")
        return {"internal_user_id": "tester"}
    def audit(conn, action, **kw):
        conn.execute("INSERT INTO audit VALUES (?)", (json.dumps(kw["after"]),))
    async def no_call(*args):
        raise AssertionError("Provider called")
    def no_secret(*args):
        raise AssertionError("Secret touched")
    app = FastAPI()
    deps = SimpleNamespace(db=db, require_admin=auth, record_audit=audit, secret_get=no_secret,
                           secret_set=no_secret, secret_delete=no_secret,
                           openrouter_economy_settings=lambda: {"tokenRub": 5})
    app.include_router(create_polza_admin_router(deps, probe=no_call, catalog_fetch=no_call), prefix="/api/admin")
    return TestClient(app, headers={"Authorization":"Test admin"}), db, catalog


def revision(client):
    return client.get(PATH).json()["retail"]["revision"]


def put(client, model=MODEL, entry=None, rev=None):
    return client.put(PATH, json={"revision": revision(client) if rev is None else rev,
                                  "modelId": model, "entry": BASE if entry is None else entry})


def test_reviewed_catalog_and_margin_required_for_batch(admin):
    c, db, _ = admin
    payload = {"revision": revision(c), "modelId": MODEL, "entry": BASE}
    for stale in ("0:4000", "1:3999", ""):
        reply = c.put(PATH, json=payload, headers={"X-IZO-Polza-Pricing": stale})
        assert reply.status_code == 409 and reply.json()["detail"] == "POLZA_RETAIL_STALE"
    assert c.get(PATH).json()["retail"]["rows"] == {}
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 0
    assert c.put(PATH, json=payload, headers={"X-IZO-Polza-Pricing": "1:4000"}).status_code == 200


def test_auth_and_no_store(admin):
    c, _, _ = admin
    assert c.get(PATH, headers={"Authorization":"wrong"}).status_code == 403
    assert c.put(PATH, json={}, headers={"Authorization":"wrong"}).status_code == 403
    r = c.get(PATH)
    assert r.headers["cache-control"] == "no-store"
    assert r.json()["retail"]["rows"] == {} and len(revision(c)) == 64
    # The same validated env list drives the exported routed ids (canonical public ids, sorted).
    assert r.json()["routedModels"] == ["polza:deepseek/chat", "polza:qwen/model"]
    assert put(c).json()["routedModels"] == ["polza:deepseek/chat", "polza:qwen/model"]


def test_routed_models_export_follows_env_and_stays_private(admin, monkeypatch):
    c, _, _ = admin
    monkeypatch.setenv("POLZA_CHAT_RELAY_MODELS", "")
    body = c.get(PATH).json()
    assert body["routedModels"] == [] and body["retail"]["rows"] == {}
    # Invalid bounded lists fail closed to an empty export, never to a guess.
    monkeypatch.setenv("POLZA_CHAT_RELAY_MODELS", "bad id/with space")
    assert c.get(PATH).json()["routedModels"] == []
    monkeypatch.setenv("POLZA_CHAT_RELAY_MODELS", ",".join(f"m{i}/x" for i in range(17)))
    assert c.get(PATH).json()["routedModels"] == []
    assert c.get(PATH, headers={"Authorization":"wrong"}).status_code == 403


def test_publish_exact_flat_map_cas_no_key_or_draft(admin):
    c, db, _ = admin
    rev = revision(c)
    assert put(c, rev=rev).status_code == 200
    assert put(c, model=OTHER, rev=rev).status_code == 409
    assert put(c, model=OTHER, entry={**BASE, "plans": ["pro"]}).status_code == 200
    with db() as conn:
        raw = json.loads(conn.execute("SELECT value_json FROM admin_settings WHERE key=?", (RETAIL_SETTINGS_KEY,)).fetchone()[0])
        assert raw == {MODEL: BASE, OTHER:{**BASE,"plans":["pro"]}}
        assert conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM admin_settings WHERE key LIKE '%draft%'").fetchone()[0] == 0


@pytest.mark.parametrize("changes", [
    {"retailInRub":"9.99"}, {"retailOutRub":"19.99"}, {"retailInRub":"1E+1"},
    {"retailInRub":10.0}, {"creditRub":"0"}, {"maxReserveMilli":1},
    {"maxOutputTokens":True}, {"maxOutputTokens":513}, {"plans":["mini","mini"]}, {"plans":[]},
])
def test_bad_entry_no_write(admin, changes):
    c, db, _ = admin
    assert put(c, entry={**BASE,**changes}).status_code == 422
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM admin_settings WHERE key=?", (RETAIL_SETTINGS_KEY,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 0


@pytest.mark.parametrize("catalog_patch", [{"pricingVerified":False},{"currency":"USD"},
    {"pricingConditional":True},{"modelType":"image"},{"quotedUnits":["request"]}])
def test_denies_non_comparable_catalog(admin, catalog_patch):
    c, _, catalog = admin
    catalog([{**catalog_row(MODEL),**catalog_patch}])
    assert put(c).status_code == 422


def test_can_disable_when_catalog_missing_but_not_enable(admin):
    c, _, catalog = admin
    assert put(c).status_code == 200
    catalog([])
    assert put(c, entry={**BASE,"enabled":False}).status_code == 200
    assert put(c).status_code == 422


def test_malformed_persisted_doc_not_overwritten(admin):
    c, db, _ = admin
    with db() as conn:
        conn.execute("INSERT INTO admin_settings VALUES (?,?,?)", (RETAIL_SETTINGS_KEY, '{"rows":{}}', "old"))
    assert c.get(PATH).status_code == 503
    assert put(c, rev="0"*64).status_code == 503


def test_cannot_publish_model_not_in_deployed_relay(admin, monkeypatch):
    c, db, _ = admin
    monkeypatch.setenv("POLZA_CHAT_RELAY_MODELS", "qwen/model")
    response = put(c)
    assert response.status_code == 422 and response.json()["detail"] == "POLZA_RETAIL_MODEL_NOT_ROUTED"
    # The export shows exactly the routed subset the frontend must gate on.
    assert c.get(PATH).json()["routedModels"] == ["polza:qwen/model"]
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 0

def test_quick_deepseek_uses_product_economy_and_preserves_existing_caps(admin, monkeypatch):
    client, db, catalog = admin
    target = "polza:deepseek/deepseek-v4.1-flash-1017"
    monkeypatch.setenv("POLZA_CHAT_RELAY_MODELS", target.removeprefix("polza:"))
    catalog([{**catalog_row(target), "inputPerMillionRub": "9.68856000", "outputPerMillionRub": "12.11070000"}])
    entry = {"enabled": True, "plans": ["pro"], "retailInRub": "16.15", "retailOutRub": "20.19"}
    rev = revision(client)
    assert put(client, model=target, entry={**entry, "retailInRub": "2"}, rev=rev).status_code == 422
    response = put(client, model=target, entry=entry, rev=rev)
    assert response.status_code == 200
    saved = response.json()["retail"]["rows"][target]
    assert saved["creditRub"] == "5"
    assert saved["maxInputTokens"] == 262144 and saved["maxOutputTokens"] == 512
    assert saved["maxReserveMilli"] == 849
    assert put(client, model=target, entry=entry, rev=rev).status_code == 409
    updated = put(client, model=target, entry={**entry, "plans": ["plus"]})
    assert updated.status_code == 200
    assert updated.json()["retail"]["rows"][target] == {**saved, "plans": ["plus"]}
    higher = put(client, model=target, entry={**entry, "retailInRub": "19.38", "retailOutRub": "24.23"})
    assert higher.status_code == 200
    repriced = higher.json()["retail"]["rows"][target]
    assert repriced["maxReserveMilli"] == 1019 and repriced["creditRub"] == saved["creditRub"]
    assert repriced["maxInputTokens"] == saved["maxInputTokens"] and repriced["maxOutputTokens"] == saved["maxOutputTokens"]
    monkeypatch.setenv("POLZA_CHAT_RELAY_MODELS", "")
    disabled = put(client, model=target, entry={**entry, "enabled": False, "retailInRub": "19.38", "retailOutRub": "24.23"})
    assert disabled.status_code == 200
    assert disabled.json()["retail"]["rows"][target] == {**repriced, "enabled": False}
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 4
