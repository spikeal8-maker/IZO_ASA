"""Polza admin must not reveal credentials or activate paid routing."""

import asyncio
import os
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from backend.app.api.routers.polza_admin import KEY_NAME, create_polza_admin_router
from backend.app.integrations.polza_balance import BALANCE_URL, KEY_URL, check_polza_key

FAKE = "pza_synthetic_test_value"
ROW = {"modelId": "deepseek/example", "costIn": "0.12450000",
       "costOut": None, "priceIn": "0", "priceOut": "2.5"}
KEY_RESPONSE = {"limit": 5, "limit_remaining": 0, "usage": 5,
                "usage_daily": 2, "usage_weekly": 3, "usage_monthly": 4,
                "label": FAKE, "creator_user_id": "not-returned"}


class _MemorySecretStore:  # MemorySecretStore pattern: file holds metadata only, secret stays in memory
    source = "test-memory"

    def __init__(self, root):
        self.root, self.values = root, {}

    def path_for(self, name): return self.root / f"{name}.secret"
    def get(self, name): return self.values.get(name, "")
    def exists(self, name): return bool(self.get(name))

    def set(self, name, value):
        self.root.mkdir(parents=True, exist_ok=True)
        self.path_for(name).write_text('{"updatedAt": "test"}', encoding="utf-8")
        self.values[name] = value

    def delete(self, name):
        self.path_for(name).unlink(missing_ok=True)
        return self.values.pop(name, None) is not None


@pytest.fixture
def admin_app(tmp_path):
    from backend.app.security.linux_secret_store import LinuxSecretStore

    db_file = tmp_path / "test.sqlite"
    def db():
        return sqlite3.connect(db_file)
    with db() as conn:
        conn.execute("CREATE TABLE admin_settings(key TEXT PRIMARY KEY, value_json TEXT, updated_at TEXT)")
    store = (LinuxSecretStore if os.name == "posix" else _MemorySecretStore)(tmp_path / "secrets")
    store.set("openrouter_api_key", "different-provider")
    audit, called = [], []
    def require_admin(request: Request):
        if request.headers.get("authorization") != "Test admin":
            raise HTTPException(403, "ADMIN_REQUIRED")
        return {"internal_user_id": 1}
    async def probe(key: str):
        called.append(key)
        return {"verified": True, "keyUsageRub": {"limit_remaining": "0"}}
    def record(*args, **kwargs):
        audit.append(kwargs["after"])
    deps = SimpleNamespace(db=db, require_admin=require_admin, secret_get=store.get,
                           secret_set=store.set, secret_delete=store.delete, record_audit=record,
                           openrouter_economy_settings=lambda: {"tokenRub":"0.5"})
    def client():
        app = FastAPI()
        app.include_router(create_polza_admin_router(deps, probe), prefix="/api/admin")
        return TestClient(app, headers={"Authorization": "Test admin"})
    return client, store, audit, called, db


def test_key_requires_admin_and_is_never_returned(admin_app):
    client, store, audit, called, _ = admin_app
    c = client()
    prefix = "/api/admin/polza"
    for method, route in (("GET", "/settings"), ("PUT", "/key"), ("POST", "/key/check"),
                          ("DELETE", "/key"), ("PUT", "/pricing")):
        assert c.request(method, prefix + route, headers={"Authorization": "wrong"}).status_code == 403
    assert c.post(prefix + "/key/check").json()["reason"] == "NO_KEY"
    assert c.put(prefix + "/key", json={"key": "sk-or-not-this-provider"}).status_code == 422
    response = c.put(prefix + "/key", json={"key": FAKE})
    assert response.json() == {"configured": True}
    assert response.headers["cache-control"] == "no-store"
    assert called == [] and store.get(KEY_NAME) == FAKE
    assert FAKE.encode() not in store.path_for(KEY_NAME).read_bytes()
    restored = client()
    assert restored.get(prefix + "/settings").json()["configured"] is True
    assert restored.post(prefix + "/key/check").json()["verified"] is True
    assert called == [FAKE] and FAKE not in str(audit)
    assert c.delete(prefix + "/key").json() == {"configured": False}
    assert store.get("openrouter_api_key") == "different-provider"


def test_health_is_admin_only_sanitized_and_single_flight_cached(admin_app):
    client, _, _, called, _ = admin_app
    c = client()
    prefix = "/api/admin/polza"
    assert c.get(prefix + "/health", headers={"Authorization": "wrong"}).status_code == 403
    assert c.get(prefix + "/health").json()["status"] == "NO_KEY"
    assert c.put(prefix + "/key", json={"key": FAKE}).status_code == 200
    health = c.get(prefix + "/health")
    assert health.headers["cache-control"] == "no-store"
    body = health.json()
    assert body["status"] == "LIMIT_EXHAUSTED"
    assert body["verified"] and body["checkedAt"]
    assert body["balanceRub"] == {} and body["lastConfirmedBalanceRub"] == {}
    assert body["keyUsageRub"] == {"limit_remaining": "0"}
    assert "keyGeneration" not in body and FAKE not in health.text
    assert c.post(prefix + "/key/check").json()["verified"]
    assert c.get(prefix + "/health").json() == body
    assert called == [FAKE]
    assert c.delete(prefix + "/key").json() == {"configured": False}
    assert c.get(prefix + "/health").json()["status"] == "NO_KEY"


def test_pricing_roundtrip_and_stale_update(admin_app):
    client, _, _, _, db = admin_app
    prefix = "/api/admin/polza"
    c = client()
    assert c.get(prefix + "/settings").json()["pricing"] == {"revision": 0, "rows": []}
    first = c.put(prefix + "/pricing", json={"revision": 0, "rows": [ROW]})
    assert first.json()["pricing"] == {"revision": 1, "rows": [ROW]}
    assert c.put(prefix + "/pricing", json={"revision": 0, "rows": []}).status_code == 409
    assert client().get(prefix + "/settings").json()["pricing"] == first.json()["pricing"]
    with db() as conn:
        assert len(conn.execute("SELECT key FROM admin_settings").fetchall()) == 1


@pytest.mark.parametrize("change", [{"costIn": 1.25}, {"priceOut": "-1"}, {"priceIn": "1e10"},
                                    {"modelId": "https://polza.ai"}, {"priceIn": "0.000000001"}])
def test_invalid_price_is_rejected(admin_app, change):
    c = admin_app[0]()
    response = c.put("/api/admin/polza/pricing", json={"revision": 0, "rows": [{**ROW, **change}]})
    assert response.status_code == 422


@pytest.mark.parametrize("cap", [0, None])
def test_key_and_balance_are_separate_and_do_not_reflect_upstream_data(cap):
    called = []
    def handle(request):
        assert request.method == "GET" and request.headers["authorization"] == "Bearer " + FAKE
        called.append(str(request.url))
        if str(request.url) == KEY_URL:
            return httpx.Response(200, json={**KEY_RESPONSE, "limit_remaining": cap})
        assert str(request.url) == BALANCE_URL
        return httpx.Response(200, json={"amount": "5.12340000", "available": "0", "label": FAKE})
    status = asyncio.run(check_polza_key(FAKE, transport=httpx.MockTransport(handle)))
    assert status["verified"] and status["keyUsageRub"]["limit_remaining"] == ("0" if cap == 0 else None)
    assert status["balanceRub"] == {"amount": "5.12340000", "available": "0"}
    assert FAKE not in str(status) and called == [KEY_URL, BALANCE_URL]


@pytest.mark.parametrize("code,body", [(200, {"data": []}), (403, {"error": FAKE}), (302, {})])
def test_bad_key_is_not_verified_and_does_not_read_balance(code, body):
    def handle(request):
        assert str(request.url) == KEY_URL
        return httpx.Response(code, json=body, headers={"Location": "https://invalid.example/"})
    status = asyncio.run(check_polza_key(FAKE, transport=httpx.MockTransport(handle)))
    assert not status["verified"] and FAKE not in str(status)


def test_balance_failure_does_not_relabel_valid_key():
    def handle(request):
        return (httpx.Response(200, json=KEY_RESPONSE) if str(request.url) == KEY_URL
                else httpx.Response(403, json={"error": FAKE}))
    status = asyncio.run(check_polza_key(FAKE, transport=httpx.MockTransport(handle)))
    assert status["verified"] and status["balanceReason"] == "ACCESS_DENIED"
    assert "balanceRub" not in status and FAKE not in str(status)


def test_required_relay_uses_fixed_socket_and_never_retries_direct(monkeypatch):
    from backend.app.integrations import polza_balance

    requests = []

    def fail(request):
        requests.append(str(request.url))
        raise httpx.ConnectError("socket unavailable", request=request)

    def transport(**options):
        assert options == {"uds": "/run/izo-polza/polza.sock", "retries": 0, "trust_env": False}
        return httpx.MockTransport(fail)

    monkeypatch.setenv("IZO_POLZA_ADMIN_RELAY", "required")
    monkeypatch.setattr(polza_balance.httpx, "AsyncHTTPTransport", transport)
    assert asyncio.run(check_polza_key(FAKE)) == {"verified": False, "reason": "PROVIDER_UNAVAILABLE"}
    assert requests == ["http://localhost/api/v1/key"]


def test_required_relay_checks_key_and_balance_at_fixed_paths(monkeypatch):
    requests = []

    def record(request):
        requests.append(str(request.url))
        assert request.headers["authorization"] == "Bearer " + FAKE
        return httpx.Response(200, json=KEY_RESPONSE if request.url.path.endswith("/key")
                              else {"amount": "5", "available": "3"})

    monkeypatch.setenv("IZO_POLZA_ADMIN_RELAY", "required")
    result = asyncio.run(check_polza_key(FAKE, transport=httpx.MockTransport(record)))
    assert result["verified"] and result["balanceRub"]["available"] == "3"
    assert requests == ["http://localhost/api/v1/key", "http://localhost/api/v2/balance"]


def test_admin_image_policy_no_secret_reads_and_guards(admin_app):
    factory, _, audit, calls, db = admin_app
    client = factory()
    PATH = '/api/admin/polza/image-policy'
    from backend.app.services import polza_image_quote as quote
    from backend.app.services.polza_catalog import CATALOG_SETTINGS_KEY
    from datetime import datetime, timezone
    import json
    assert client.get(PATH,headers={"Authorization":"test-user"}).status_code==403
    assert client.put(PATH,headers={"Authorization":"test-user"},json={}).status_code==403
    state=client.get(PATH)
    assert state.status_code==200 and state.headers["Cache-Control"]=="no-store"
    state=state.json()
    assert state["supplierRub"] is None and not state["policy"]["enabled"]
    rev=state["revision"]
    law=dict(enabled=True,plans=["plus"],retailRub="4.01",creditRub=".5",supplierCapRub="3")
    assert client.put(PATH,json={"revision":rev,"policy":law}).status_code==422
    law["creditRub"]="0.5"
    assert client.put(PATH,json={"revision":rev,"policy":law}).status_code==422
    assert not audit and client.get(PATH).json()["revision"]==rev
    now=datetime.now(timezone.utc).isoformat()
    raw=dict(id=quote.MODEL_ID,upstreamId="bytedance/seedream-4",provider="polza",modelType="image",
             currency="RUB",pricingConditional=False,quotedUnits=[dict(unit="per_request",amount="3.00")])
    snap=dict(revision=2,fetchedAt=now,lastError=None,rows=[raw])
    with db() as c:
        c.execute("INSERT INTO admin_settings VALUES (?,?,?)",(CATALOG_SETTINGS_KEY,json.dumps(snap),now))
    assert client.get(PATH).json()["supplierRub"]=="3.00"
    enabled=client.put(PATH,json={"revision":rev,"policy":law})
    assert enabled.status_code==200 and enabled.json()["policy"]["enabled"] and len(audit)==1
    assert client.put(PATH,json={"revision":rev,"policy":law}).status_code==409
    assert quote.quote_image(db(),plan="plus").tokens==9
    off=client.put(PATH,json={"revision":enabled.json()["revision"],"policy":law|{"enabled":False}})
    assert off.status_code==200 and not client.get(PATH).json()["policy"]["enabled"]
    assert calls == []
    with pytest.raises(ValueError,match="DISABLED"): quote.quote_image(db(),plan="plus")


def test_nano_banana_admin_policy_is_model_scoped_and_closed_by_default(admin_app, monkeypatch):
    from backend.app.services import polza_image_quote as quote
    from backend.app.services.polza_catalog import save_refreshed
    from datetime import datetime, timezone

    factory, _, audit, calls, db = admin_app
    api = factory()
    path = "/api/admin/polza/image-policy"
    params = {"model": quote.NANO_BANANA_ID}
    for key in ("IZO_POLZA_NANO_BANANA_ADMISSION_ENABLED", "IZO_POLZA_IMAGE_ADMISSION_ENABLED"):
        monkeypatch.delenv(key, raising=False)

    assert api.get(path, params=params, headers={"Authorization": "wrong"}).status_code == 403
    assert api.get(path, params={"model": "polza:a/b"}).status_code == 422
    with db() as c:
        save_refreshed(c,[dict(id=quote.NANO_BANANA_ID,upstreamId=quote.NANO_BANANA_ID.removeprefix("polza:"),
            provider="polza",modelType="image",currency="RUB",pricingConditional=False,
            quotedUnits=[dict(unit="per_request",amount="2.90")])],now=datetime.now(timezone.utc).isoformat())
    default = api.get(path).json()
    initial = api.get(path, params=params).json()
    assert initial["supplierRub"] == "2.90" and initial["routeReady"] is False
    assert not initial["policy"]["enabled"]
    body = {"revision":initial["revision"],"policy":{"enabled":True,"plans":["plus"],"retailRub":"4.84",
                                                    "previewQuoteRub":"2.90"}}
    assert api.put(path, params=params, json=body).status_code == 503
    monkeypatch.setenv("IZO_POLZA_NANO_BANANA_ADMISSION_ENABLED", "1")
    assert api.put(path, params=params, json=body).status_code == 503
    monkeypatch.setenv("IZO_POLZA_IMAGE_ADMISSION_ENABLED", "1")
    assert api.put(path, params=params, json=body, headers={"Authorization":"wrong"}).status_code == 403
    enabled = api.put(path, params=params, json=body)
    assert enabled.status_code == 200 and enabled.json()["model"] == quote.NANO_BANANA_ID
    assert enabled.json()["routeReady"] is True and enabled.json()["policy"]["plans"] == ["plus"]
    assert enabled.json()["policy"]["creditRub"] == "0.5" and enabled.json()["policy"]["supplierCapRub"] == "2.9"
    assert audit[-1]["model"] == quote.NANO_BANANA_ID and calls == []
    assert api.get(path).json() == default
    assert api.put(path, params=params, json=body).status_code == 409


def test_recommended_draft_checks_current_catalog_before_write(admin_app):
    from backend.app.services.polza_catalog import save_refreshed

    client, _, _, called, db = admin_app
    api = client()
    route = "/api/admin/polza/pricing"
    row = {"upstreamId":"deepseek/example","currency":"RUB","group":"text","modelType":"chat",
           "pricingVerified":True,"pricingConditional":False,"quotedUnits":None,
           "inputPerMillionRub":"7.50","outputPerMillionRub":"22.50"}
    pair = {"modelId":"deepseek/example","basisPoints":3877,"supplierIn":"750000000","supplierOut":"2250000000"}
    draft = {**ROW,"priceIn":"12.2488976","priceOut":"36.7466928"}
    with db() as c:
        save_refreshed(c,[row],now="2026-12-11T00:00:00+00:00")
        c.execute('INSERT INTO admin_settings VALUES ("active_retail_sentinel","unchanged","unchanged")')
    accepted = api.put(route, json={"revision":0,"rows":[draft],"recommendations":[pair]})
    assert accepted.status_code == 200 and accepted.json()["pricing"] == {"revision":1,"rows":[draft]}
    with db() as c:
        save_refreshed(c,[{**row,"inputPerMillionRub":"7.51"}],now="2026-12-11T00:05:00+00:00")
    stale = api.put(route, json={"revision":1,"rows":[draft],"recommendations":[pair]})
    assert stale.status_code == 409 and stale.json()["detail"] == "POLZA_RECOMMENDATION_STALE"
    assert api.get("/api/admin/polza/settings").json()["pricing"] == accepted.json()["pricing"]
    with db() as c:
        assert c.execute("SELECT value_json FROM admin_settings WHERE key='active_retail_sentinel'").fetchone()==("unchanged",)
    assert called == []


def test_provider_health_singleflight_and_late_probe_cannot_restore_previous_key() -> None:
    import asyncio
    from decimal import Decimal
    from backend.app.integrations.polza_health import ProviderHealth

    async def verify():
        health = ProviderHealth()
        started, release = asyncio.Event(), asyncio.Event()
        current = ["first-test-key"]
        calls = []

        async def key():
            return current[0]

        async def probe(value):
            calls.append(value)
            if value == "first-test-key":
                started.set()
                await release.wait()
            amount = "20" if value == "first-test-key" else "0"
            return {"verified": True, "keyUsageRub": {"limit_remaining": None},
                    "balanceRub": {"amount": "20", "available": amount}}

        first = asyncio.create_task(health.refresh(key, probe))
        await asyncio.wait_for(started.wait(), 1)
        same = asyncio.create_task(health.refresh(key, probe))
        await asyncio.sleep(0)
        current[0] = "second-test-key"
        newest = await asyncio.wait_for(health.refresh(key, probe), 1)
        release.set()
        first_result, same_result = await asyncio.wait_for(asyncio.gather(first, same), 1)

        assert calls == ["first-test-key", "second-test-key"]
        assert first_result.status == same_result.status == "KEY_CHANGED"
        assert newest.status == "SPENDABLE_ZERO"
        assert not health.allows_new("first-test-key")
        assert not health.allows_new("second-test-key", Decimal(0))
        assert health.admin("second-test-key")["lastConfirmedBalanceRub"]["available"] == "0"

    asyncio.run(verify())


def test_concurrent_cold_reads_with_identical_key_share_confirmed_result() -> None:
    import asyncio
    from backend.app.integrations.polza_health import ProviderHealth

    async def verify():
        health = ProviderHealth()
        both_reading, key_ready = asyncio.Event(), asyncio.Event()
        reads, probes = 0, []

        async def key():
            nonlocal reads
            reads += 1
            if reads == 2:
                both_reading.set()
            await key_ready.wait()
            return "same-fixture-key"

        async def probe(value):
            probes.append(value)
            return {"verified": True, "keyUsageRub": {"limit_remaining": None},
                    "balanceRub": {"amount": "20", "available": "20"}}

        first, second = (asyncio.create_task(health.refresh(key, probe)) for _ in range(2))
        await asyncio.wait_for(both_reading.wait(), 1)
        key_ready.set()
        before, after = await asyncio.wait_for(asyncio.gather(first, second), 1)
        assert before.status == after.status == "OK"
        assert probes == ["same-fixture-key"]

    asyncio.run(verify())


def test_real_key_replacement_stays_pending_without_old_balance(monkeypatch) -> None:
    import asyncio
    from types import SimpleNamespace
    from backend.app.api.routers import phone_chat

    async def verify():
        old_started, old_release = asyncio.Event(), asyncio.Event()
        current = ["first-test-key"]
        monkeypatch.setattr(phone_chat.polza_text_route, "ready_key", lambda *_: current[0])

        async def probe(key):
            if key == "first-test-key":
                old_started.set()
                await old_release.wait()
            return {"verified": True, "keyUsageRub": {"limit_remaining": None},
                    "balanceRub": {"amount": "20", "available": "20"}}

        deps = SimpleNamespace(polza_api_key=None, polza_transport=None, polza_health_probe=probe)
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
        old = asyncio.create_task(phone_chat._healthy_polza_key(request, deps))
        await asyncio.wait_for(old_started.wait(), 1)
        current[0] = "second-test-key"
        new = await phone_chat._healthy_polza_key(request, deps)
        old_release.set()
        assert new == ("second-test-key", False)
        assert await old == ("", True)

    asyncio.run(verify())

def test_target_margin_is_persistent_admin_preference_not_a_price_or_publication(admin_app):
    client, store, audit, called, db = admin_app
    c, prefix = client(), "/api/admin/polza"
    settings = c.get(prefix + "/settings").json()
    assert settings["targetMarginBps"] == 4000
    assert c.put(prefix + "/target-margin", json={"targetMarginBps": 3575}, headers={"Authorization": "wrong"}).status_code == 403
    assert all(c.put(prefix + "/target-margin", json={"targetMarginBps": bad}).status_code == 422 for bad in (True, -1, 10000, 20.25, "40", None))
    assert c.put(prefix + "/target-margin", json={"targetMarginBps": 3575, "retail": []}).status_code == 422
    r = c.put(prefix + "/target-margin", json={"targetMarginBps": 3575})
    assert (r.status_code, r.headers["cache-control"], r.json()) == (200, "no-store", {"targetMarginBps": 3575})
    assert client().get(prefix + "/settings").json() == {**settings, "targetMarginBps": 3575}
    with db() as conn:
        assert conn.execute("SELECT key FROM admin_settings").fetchall() == [("polza_target_margin_bps_v1",)]
    assert audit == [{"targetMarginBps": 3575}] and called == []
    assert client().put(prefix + "/target-margin", json={"targetMarginBps": 0}).json() == {"targetMarginBps": 0}
    assert client().get(prefix + "/settings").json()["targetMarginBps"] == 0
    assert client().put(prefix + "/target-margin", json={"targetMarginBps": 10000}).status_code == 422
    assert client().get(prefix + "/settings").json() == {**settings, "targetMarginBps": 0}
    assert audit == [{"targetMarginBps": 3575}, {"targetMarginBps": 0}] and called == []
    assert store.get("openrouter_api_key") == "different-provider"


# --- Nano Banana 3 admin QA estimate: read-only price check, never a dispatch.

QA_URL = "/api/admin/polza/qa-image-estimate"
QA_RATES = {"1K": "3.00", "2K": "4.50", "4K": "6.75", "8K": "13.50"}


def qa_catalog(admin_app):
    """Persist one real normalized Nano Banana 3 snapshot through the service."""
    from backend.app.integrations.polza import parse_polza_models
    from backend.app.services.polza_catalog import save_refreshed
    from backend.app.services.polza_catalog_supplier_rates import with_catalog_supplier_rates

    tiers = ([{"conditions": [], "cost_rub": "13.50"}]
             + [{"conditions": [f"image_resolution={key}"], "cost_rub": value} for key, value in QA_RATES.items()])
    payload = {"data": [{"id": "google/gemini-nano-banana-3", "type": "image",
                         "top_provider": {"name": "mie", "pricing": {"currency": "RUB", "tiers": tiers}},
                         "endpoints": ["/api/v1/media", "/api/v1/images/generations"],
                         "parameters": {"image_resolution": {"values": list(QA_RATES)}}}]}
    rows = with_catalog_supplier_rates(payload, parse_polza_models(payload))
    _, _, _, _, db = admin_app
    with db() as conn:
        return save_refreshed(conn, rows, now=datetime.now(timezone.utc).isoformat())


def qa_get(client, query):
    return client.get(QA_URL + query)

def qa_get(client, query):
    return client.get(QA_URL + query)


def test_qa_estimate_requires_admin_is_read_only_and_never_probes(admin_app):
    """Admin-only, no-store, pure SELECT, and no audit row or supplier probe."""
    client, _, audit, called, db = admin_app
    from backend.app.services.polza_catalog import CATALOG_SETTINGS_KEY

    qa_catalog(admin_app)
    c, query = client(), "?revision=1&resolution=4K&budgetRub=8.00"
    # httpx merges client defaults, so an empty header exercises real denial.
    for auth in ("", "wrong"):
        assert qa_get(c, query).status_code == 200
        assert c.get(QA_URL + query, headers={"Authorization": auth}).status_code == 403
    response = qa_get(c, query)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json() == {"canEstimate": True, "estimatedCostRub": "6.75", "canDispatch": False,
                               "blocker": "POLZA_QA_VENDOR_HARD_CAP_UNVERIFIED", "catalogRevision": 1}
    with db() as conn:
        assert [row[0] for row in conn.execute("SELECT key FROM admin_settings")] == [CATALOG_SETTINGS_KEY]
    assert audit == [] and called == []


def test_qa_estimate_rejects_query_outside_the_strict_allowlist(admin_app):
    """price/route/mode/identity stay server-owned; gaps and duplicates are rejected."""
    client, _, audit, called, _ = admin_app
    qa_catalog(admin_app)
    c, base = client(), "?revision=1&resolution=1K&budgetRub=8.00"
    extra = ("&model=acme/cheap", "&provider=other", "&route=automatic", "&mode=image_to_image",
             "&user_id=7", "&priceRub=0.01", "&revision=1", "&output=2")
    bad = [base + item for item in extra] + ["", "?", "?revision=1", "?resolution=1K", "?budgetRub=8.00",
        "?revision=1&resolution=16K&budgetRub=8.00", "?revision=abc&resolution=1K&budgetRub=8.00",
        "?revision=-1&resolution=1K&budgetRub=8.00", "?revision=1&revision=1&resolution=1K&budgetRub=8.00"]
    for query in bad:
        assert qa_get(c, query).status_code == 422, query
    assert audit == [] and called == []


def test_qa_estimate_is_exact_revision_and_priced_from_real_catalogue(admin_app):
    """Only a revision mismatch conflicts; every size is priced from persisted data."""
    client, store, audit, called, db = admin_app
    from backend.app.services.polza_catalog import record_refresh_failure

    store.set(KEY_NAME, FAKE)
    qa_catalog(admin_app)
    c = client()
    for resolution, cost in QA_RATES.items():
        body = qa_get(c, f"?revision=1&resolution={resolution}&budgetRub=100")
        assert body.status_code == 200, resolution
        assert (body.json()["canEstimate"], body.json()["estimatedCostRub"]) == (True, cost), resolution
        assert body.json()["canDispatch"] is False
    # A budget below the exact price is closed and never rounded away.
    tight = qa_get(c, "?revision=1&resolution=1K&budgetRub=2.99")
    assert tight.json()["blocker"] == "POLZA_QA_OVER_BUDGET" and tight.json()["canEstimate"] is False
    assert tight.json()["estimatedCostRub"] == "3.00"
    assert qa_get(c, "?revision=1&resolution=1K&budgetRub=3.00").json()["canEstimate"] is True
    # Only a changed catalogue revision is a conflict.
    stale = qa_get(c, "?revision=99&resolution=1K&budgetRub=8.00")
    assert (stale.status_code, stale.json()["blocker"]) == (409, "POLZA_QA_CATALOG_REVISION_STALE")
    assert stale.json()["canEstimate"] is False and stale.json()["canDispatch"] is False
    # Other blockers stay 200 with an explicit safe machine status.
    for query, code in (("?revision=1&resolution=8K&budgetRub=8.00", "POLZA_QA_OVER_BUDGET"),
                        ("?revision=1&resolution=1K&budgetRub=not-a-number", "POLZA_QA_BUDGET_INVALID")):
        body = qa_get(c, query)
        assert (body.status_code, body.json()["blocker"]) == (200, code), query
        assert body.json()["canEstimate"] is False and body.json()["canDispatch"] is False
    with db() as conn:
        record_refresh_failure(conn, "POLZA_CATALOG_UNREACHABLE", now=datetime.now(timezone.utc).isoformat())
    # A failed refresh keeps the last good revision, so the same revision is still exact.
    failed = qa_get(c, "?revision=1&resolution=1K&budgetRub=8.00")
    assert failed.status_code == 200 and failed.json()["blocker"] == "POLZA_QA_CATALOG_REFRESH_FAILED"
    assert failed.json()["canDispatch"] is False and failed.json()["estimatedCostRub"] is None
    assert FAKE not in tight.text and "pza_" not in tight.text and "Traceback" not in tight.text
    assert "sqlite" not in tight.text.lower()
    assert audit == [] and called == [] and store.get(KEY_NAME) == FAKE
