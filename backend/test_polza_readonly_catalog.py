"""POLZA-READONLY-CATALOG-001: strict private-socket catalog, no credentials, no charges.

The catalog has exactly one transport (a dedicated Unix socket, opt-in via
POLZA_CATALOG_UNIX_SOCKET) or is offline by default; there is no public URL,
no TCP fallback and no proxy. These tests drive the real service code with an
injected mock transport plus the real router; the real-socket and Docker
app+relay acceptance lives in test_polza_catalog_socket_e2e.py.
"""

import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from backend.app.api.routers.polza_admin import create_polza_admin_router
from backend.app.services import polza_catalog as svc

PREFIX = "/api/admin/polza"
NOW = datetime.now(timezone.utc).isoformat()
RUB_CATALOG = {"data": [
    {"id": "deepseek/v4-chat", "name": "DeepSeek V4", "context_length": 128000,
     "top_provider": {"pricing": {"currency": "RUB", "prompt_per_million": "7.50",
                                  "completion_per_million": "22.50"}}},
    {"id": "acme/unpriced", "top_provider": {"pricing": {"currency": "USD",
                                                         "prompt_per_million": "2", "completion_per_million": "4"}}},
    {"id": "acme/bare"},
]}


@pytest.fixture(autouse=True)
def _no_socket_env(monkeypatch):
    """Every test starts offline; socket mode is always an explicit choice."""
    monkeypatch.delenv(svc.CATALOG_SOCK_ENV, raising=False)


def ok_transport(payload=None):
    return httpx.MockTransport(lambda request: httpx.Response(200, json=payload if payload is not None else RUB_CATALOG))


async def good_fetch(payload=None):
    """Awaitable inside the app loop: real service fetch over a mock transport."""
    return await svc.fetch_private_catalog(transport=ok_transport(payload))


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "catalog.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE admin_settings(key TEXT PRIMARY KEY, value_json TEXT, updated_at TEXT)")
        conn.execute("CREATE TABLE audit_logs(id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT, after_json TEXT)")
    return path


def db_for(path):
    def db():
        return sqlite3.connect(path)
    return db


@pytest.fixture
def admin_app(db_path):
    audit: list = []
    db = db_for(db_path)

    def require_admin(request: Request):
        if request.headers.get("authorization") != "Test admin":
            raise HTTPException(403, "ADMIN_REQUIRED")
        return {"internal_user_id": 1}

    def record(conn, action, **kwargs):
        audit.append((action, kwargs["after"]))
        conn.execute(
            "INSERT INTO audit_logs(action, after_json) VALUES (?, ?)",
            (action, json.dumps(kwargs["after"])),
        )

    deps = SimpleNamespace(db=db, require_admin=require_admin, record_audit=record)
    state = {"fetch": None, "calls": 0}

    def make_client(fetch=None):
        state["fetch"] = fetch

        async def seam():
            state["calls"] += 1
            return await fetch()

        app = FastAPI()
        app.include_router(create_polza_admin_router(deps, catalog_fetch=seam if fetch else None), prefix="/api/admin")
        return TestClient(app, headers={"Authorization": "Test admin"})

    return SimpleNamespace(client=make_client, db=db, audit=audit, state=state, path=db_path)


def audit_actions(admin_app):
    with admin_app.db() as conn:
        return [row[0] for row in conn.execute("SELECT action FROM audit_logs").fetchall()]


def stored(admin_app):
    with admin_app.db() as conn:
        row = conn.execute("SELECT value_json FROM admin_settings WHERE key = ?", (svc.CATALOG_SETTINGS_KEY,)).fetchone()
    return json.loads(row[0]) if row else None


# --- service: offline default, strict socket config, credential-free fetch ------


def test_default_is_offline_and_builds_no_transport(monkeypatch):
    monkeypatch.delenv(svc.CATALOG_SOCK_ENV, raising=False)
    built = []
    monkeypatch.setattr(svc.httpx, "AsyncHTTPTransport", lambda **kwargs: built.append(kwargs))
    with pytest.raises(svc.PolzaCatalogError) as excinfo:
        asyncio.run(svc.fetch_private_catalog())
    assert excinfo.value.code == "POLZA_CATALOG_OFFLINE"
    assert built == []  # offline never constructs any transport, let alone a socket


def test_socket_env_must_be_absolute_and_host_must_support_af_unix(monkeypatch):
    monkeypatch.setattr(svc, "socket", SimpleNamespace(AF_UNIX=1))
    monkeypatch.setenv(svc.CATALOG_SOCK_ENV, "relative/sock")
    with pytest.raises(svc.PolzaCatalogError) as excinfo:
        asyncio.run(svc.fetch_private_catalog())
    assert excinfo.value.code == "POLZA_CATALOG_SOCK_INVALID"
    monkeypatch.setenv(svc.CATALOG_SOCK_ENV, "/run/izo-polza-catalog/catalog.sock")
    monkeypatch.setattr(svc, "socket", SimpleNamespace())  # a host without AF_UNIX
    with pytest.raises(svc.PolzaCatalogError) as excinfo:
        asyncio.run(svc.fetch_private_catalog())
    assert excinfo.value.code == "POLZA_CATALOG_TRANSPORT_UNAVAILABLE"


def test_socket_transport_is_dedicated_no_proxy_and_no_retries(monkeypatch):
    monkeypatch.setattr(svc, "socket", SimpleNamespace(AF_UNIX=1))
    monkeypatch.setenv(svc.CATALOG_SOCK_ENV, "/run/izo-polza-catalog/catalog.sock")
    built = []

    class FakeTransport:
        pass

    def factory(**kwargs):
        built.append(kwargs)
        return FakeTransport()

    monkeypatch.setattr(svc.httpx, "AsyncHTTPTransport", factory)
    transport = svc.catalog_transport()
    assert isinstance(transport, FakeTransport)
    assert built == [{"uds": "/run/izo-polza-catalog/catalog.sock", "retries": 0, "trust_env": False}]


def test_fetch_is_one_fixed_credential_free_get(monkeypatch):
    seen = []

    def handler(request: httpx.Request):
        seen.append((request.method, str(request.url), dict(request.headers)))
        return httpx.Response(200, json=RUB_CATALOG)

    rows = asyncio.run(svc.fetch_private_catalog(
        transport=httpx.MockTransport(handler), timeout_seconds=10))
    assert seen == [("GET", "http://polza-relay.invalid/api/v1/models", seen[0][2])]
    assert not any(key.lower() == "authorization" for key in seen[0][2])
    assert seen[0][2].get("accept-encoding") == "identity"
    priced = next(row for row in rows if row["upstreamId"] == "deepseek/v4-chat")
    assert priced["inputPerMillionRub"] == "7.50" and priced["outputPerMillionRub"] == "22.50"
    assert priced["pricingVerified"] is True and priced["currency"] == "RUB"
    # USD is never presented as RUB; a bare row stays unpriced (null, not zero).
    usd = next(row for row in rows if row["upstreamId"] == "acme/unpriced")
    bare = next(row for row in rows if row["upstreamId"] == "acme/bare")
    assert usd["pricingVerified"] is False and usd["inputPerMillionRub"] is None
    assert bare["pricingVerified"] is False and bare["outputPerMillionRub"] is None


@pytest.mark.parametrize("response", [
    httpx.Response(200, text="<html>not json</html>"),
    httpx.Response(200, json=[]),
    httpx.Response(429, json={"error": {"code": "RATE_LIMITED"}}),
    # Redirects fail closed; the Location target is never followed.
    httpx.Response(302, headers={"Location": "https://elsewhere.invalid/x"}),
    httpx.Response(200, content=b"x" * (svc.CATALOG_MAX_BYTES + 1)),
    httpx.Response(200, content=b"x", headers={"Content-Encoding": "gzip"}),
])
def test_bad_responses_fail_closed_with_codes(response):
    def handler(request):
        return response

    with pytest.raises(svc.PolzaCatalogError) as excinfo:
        asyncio.run(svc.fetch_private_catalog(transport=httpx.MockTransport(handler)))
    assert excinfo.value.code in {
        "POLZA_CATALOG_INVALID", "POLZA_CATALOG_HTTP_ERROR", "POLZA_RESPONSE_TOO_LARGE",
        "POLZA_CONTENT_ENCODING_UNSUPPORTED",
    }


def test_redirect_target_is_never_requested():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://elsewhere.invalid/x"})

    with pytest.raises(svc.PolzaCatalogError):
        asyncio.run(svc.fetch_private_catalog(transport=httpx.MockTransport(handler)))
    assert seen == ["http://polza-relay.invalid/api/v1/models"]


def test_missing_socket_is_unreachable_never_tcp():
    # A refusing socket transport is a pure connection failure: no retry, no
    # second route, no zero-price fallback — exactly one attempt at the fixed URL.
    calls = []

    class RefusingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            calls.append(str(request.url))
            raise OSError("no such socket")

    with pytest.raises(svc.PolzaCatalogError) as excinfo:
        asyncio.run(svc.fetch_private_catalog(transport=RefusingTransport()))
    assert excinfo.value.code == "POLZA_CATALOG_UNREACHABLE"
    assert calls == ["http://polza-relay.invalid/api/v1/models"]


def test_socket_mode_uses_env_transport_and_maps_outage(monkeypatch):
    monkeypatch.setattr(svc, "socket", SimpleNamespace(AF_UNIX=1))
    monkeypatch.setenv(svc.CATALOG_SOCK_ENV, "/run/izo-polza-catalog/absent.sock")
    built = []

    def factory(**kwargs):
        built.append(kwargs)

        def handler(request):
            raise httpx.ConnectError("refused", request=request)

        return httpx.MockTransport(handler)

    monkeypatch.setattr(svc.httpx, "AsyncHTTPTransport", factory)
    with pytest.raises(svc.PolzaCatalogError) as excinfo:
        asyncio.run(svc.fetch_private_catalog())
    assert excinfo.value.code == "POLZA_CATALOG_UNREACHABLE"
    assert built == [{"uds": "/run/izo-polza-catalog/absent.sock", "retries": 0, "trust_env": False}]


def test_oversized_row_count_is_not_published(monkeypatch):
    big = {"data": [{"id": f"acme/m{index}"} for index in range(svc.CATALOG_MAX_ROWS + 1)]}
    with pytest.raises(svc.PolzaCatalogError) as excinfo:
        asyncio.run(svc.fetch_private_catalog(transport=ok_transport(big)))
    assert excinfo.value.code == "POLZA_CATALOG_TOO_LARGE"


# --- router: admin-only, explicit refresh, last-good provenance ----------------


def test_catalog_endpoints_deny_ordinary_users(admin_app):
    client = admin_app.client(lambda: asyncio.sleep(0, result=[]))
    assert client.get(PREFIX + "/catalog", headers={"Authorization": "wrong"}).status_code == 403
    assert client.post(PREFIX + "/catalog/refresh", headers={"Authorization": "wrong"}).status_code == 403
    assert admin_app.state["calls"] == 0


def test_get_catalog_never_fetches_and_starts_not_refreshed(admin_app):
    client = admin_app.client(lambda: asyncio.sleep(0, result=[]))
    body = client.get(PREFIX + "/catalog").json()
    assert body["catalog"] == {"revision": 0, "fetchedAt": None, "lastError": None, "rows": []}
    assert admin_app.state["calls"] == 0 and stored(admin_app) is None


def test_refresh_persists_snapshot_audit_and_revision(admin_app):
    client = admin_app.client(good_fetch)
    body = client.post(PREFIX + "/catalog/refresh").json()
    assert body["catalog"]["fetchedAt"] and body["catalog"]["revision"] == 1
    assert len(body["catalog"]["rows"]) == 3
    second = client.post(PREFIX + "/catalog/refresh").json()
    assert second["catalog"]["revision"] == 2
    assert audit_actions(admin_app).count("admin_polza_catalog_refreshed") == 2


def test_failed_refresh_keeps_last_good_and_marks_error(admin_app):
    calls = {"n": 0}

    async def fetch():
        calls["n"] += 1
        if calls["n"] == 1:
            return await good_fetch()
        raise svc.PolzaCatalogError("POLZA_CATALOG_UNREACHABLE")

    client = admin_app.client(fetch)
    good = client.post(PREFIX + "/catalog/refresh").json()["catalog"]
    failed = client.post(PREFIX + "/catalog/refresh")
    assert failed.status_code == 502 and failed.json()["detail"] == "POLZA_CATALOG_UNREACHABLE"
    state = client.get(PREFIX + "/catalog").json()["catalog"]
    assert state["rows"] == good["rows"] and state["fetchedAt"] == good["fetchedAt"]
    assert state["lastError"] == {"at": state["lastError"]["at"], "code": "POLZA_CATALOG_UNREACHABLE"}
    assert "admin_polza_catalog_refresh_failed" in audit_actions(admin_app)


def test_offline_default_refresh_records_failure_without_any_route(admin_app, monkeypatch):
    # No socket env and no seam: the REAL service must fail closed offline.
    monkeypatch.delenv(svc.CATALOG_SOCK_ENV, raising=False)
    built = []
    monkeypatch.setattr(svc.httpx, "AsyncHTTPTransport", lambda **kwargs: built.append(kwargs))
    client = admin_app.client(None)
    response = client.post(PREFIX + "/catalog/refresh")
    assert response.status_code == 502 and response.json()["detail"] == "POLZA_CATALOG_OFFLINE"
    assert built == []
    state = client.get(PREFIX + "/catalog").json()["catalog"]
    assert state["rows"] == [] and state["fetchedAt"] is None
    assert state["lastError"]["code"] == "POLZA_CATALOG_OFFLINE"
    assert "admin_polza_catalog_refresh_failed" in audit_actions(admin_app)


def test_corrupt_stored_state_fails_closed(admin_app):
    with admin_app.db() as conn:
        conn.execute(
            "INSERT INTO admin_settings(key, value_json, updated_at) VALUES (?, ?, ?)",
            (svc.CATALOG_SETTINGS_KEY, "{broken", NOW),
        )
    response = admin_app.client(lambda: asyncio.sleep(0, result=[])).get(PREFIX + "/catalog")
    assert response.status_code == 503 and response.json()["detail"] == "POLZA_CATALOG_SETTINGS_UNAVAILABLE"


def test_no_secret_access_and_no_credentials_in_stored_state(admin_app):
    def exploding_get(name):
        raise AssertionError("catalog refresh must never read the Polza key")

    deps_db = admin_app.db
    audit: list = []
    deps = SimpleNamespace(db=deps_db, require_admin=lambda request: {"internal_user_id": 1},
                           record_audit=lambda conn, action, **kwargs: audit.append(action),
                           secret_get=exploding_get)
    app = FastAPI()
    app.include_router(create_polza_admin_router(deps), prefix="/api/admin")
    client = TestClient(app, headers={"Authorization": "Test admin"})
    assert client.post(PREFIX + "/catalog/refresh").status_code == 502  # offline, no route
    client = admin_app.client(good_fetch)
    assert client.post(PREFIX + "/catalog/refresh").status_code == 200
    with deps_db() as conn:
        keys = [row[0] for row in conn.execute("SELECT key FROM admin_settings").fetchall()]
        value = conn.execute("SELECT value_json FROM admin_settings").fetchone()[0]
    assert keys == [svc.CATALOG_SETTINGS_KEY]
    assert "pza_" not in value and "Authorization" not in value


# --- persistence: separate IZO prices and catalog survive restarts -------------


def test_catalog_and_izo_edits_persist_through_two_restarts(admin_app):
    client = admin_app.client(good_fetch)
    assert client.post(PREFIX + "/catalog/refresh").status_code == 200
    saved = client.put(PREFIX + "/pricing", json={"revision": 0, "rows": [
        {"modelId": "deepseek/v4-chat", "costIn": None, "costOut": None, "priceIn": "1.25", "priceOut": "3.50"},
    ]}).json()
    assert saved["pricing"]["revision"] == 1
    # Two fresh "processes": new routers over the same database file only.
    for _restart in range(2):
        fresh = TestClient(_fresh_app(admin_app.path), headers={"Authorization": "Test admin"})
        catalog = fresh.get(PREFIX + "/catalog").json()["catalog"]
        pricing = fresh.get(PREFIX + "/settings").json()["pricing"]
        assert catalog["revision"] == 1 and len(catalog["rows"]) == 3
        deepseek = next(row for row in catalog["rows"] if row["upstreamId"] == "deepseek/v4-chat")
        assert deepseek["inputPerMillionRub"] == "7.50"
        assert pricing["revision"] == 1 and pricing["rows"][0]["priceIn"] == "1.25"


def test_refresh_touches_only_catalog_state_and_owner_edits_survive(admin_app):
    client = admin_app.client(good_fetch)
    # Owner-owned state carrying the SAME model id as the catalog fixture;
    # no refresh may ever touch it (publication and OpenRouter inclusion).
    with admin_app.db() as conn:
        for key, value in [
            ("assistant_models", {"chat": {"publishedApiModels": ["deepseek/v4-chat"],
                                           "enabledApiModels": ["deepseek/v4-chat"]}}),
            ("openrouter_runtime_availability", {"models": {"deepseek/v4-chat": {"available": True}}}),
        ]:
            conn.execute("INSERT INTO admin_settings(key, value_json, updated_at) VALUES (?, ?, ?)",
                         (key, json.dumps(value), NOW))
    # The owner edits the IZO price through the real route (revision guard).
    saved = client.put(PREFIX + "/pricing", json={"revision": 0, "rows": [
        {"modelId": "deepseek/v4-chat", "costIn": None, "costOut": None, "priceIn": "1.25", "priceOut": "3.50"},
    ]}).json()
    assert saved["pricing"]["revision"] == 1

    def snapshot():
        with admin_app.db() as conn:
            return {row[0]: row[1] for row in conn.execute("SELECT key, value_json FROM admin_settings")}

    before = snapshot()
    for expected_revision in (1, 2):
        refreshed = client.post(PREFIX + "/catalog/refresh").json()["catalog"]
        after = snapshot()
        changed = {key for key in set(before) | set(after) if before.get(key) != after.get(key)}
        # Only the source-tagged catalog reference and its timestamp move;
        # the IZO price edit, the publication list and the same-id OpenRouter
        # entry stay byte-identical even though the id also appears in the
        # refreshed catalog. Audit rows live in their own table by design.
        assert changed == {svc.CATALOG_SETTINGS_KEY}
        assert refreshed["revision"] == expected_revision and refreshed["lastError"] is None
        deepseek = next(row for row in refreshed["rows"] if row["upstreamId"] == "deepseek/v4-chat")
        assert deepseek["inputPerMillionRub"] == "7.50" and refreshed["fetchedAt"]
        before = after
    # Two fresh "processes" over the same isolated store keep everything.
    for _restart in range(2):
        fresh = TestClient(_fresh_app(admin_app.path), headers={"Authorization": "Test admin"})
        catalog = fresh.get(PREFIX + "/catalog").json()["catalog"]
        pricing = fresh.get(PREFIX + "/settings").json()["pricing"]
        assert catalog["revision"] == 2 and catalog["fetchedAt"]
        assert pricing["revision"] == 1 and pricing["rows"][0]["priceIn"] == "1.25"
        stored = snapshot()
        assert stored["assistant_models"] == before["assistant_models"]
        assert stored["openrouter_runtime_availability"] == before["openrouter_runtime_availability"]


def _fresh_app(path):
    db = db_for(path)
    deps = SimpleNamespace(
        db=db, require_admin=lambda request: {"internal_user_id": 1},
        record_audit=lambda conn, action, **kwargs: None,
        secret_get=lambda name: "", secret_set=lambda name, value: None, secret_delete=lambda name: None,
    )
    app = FastAPI()
    app.include_router(create_polza_admin_router(deps), prefix="/api/admin")
    return app
