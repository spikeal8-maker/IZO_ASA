"""Publication to delivery on temporary accounts, including cold and failed checks."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import httpx
import pytest

import main
from app.api.routers import polza_admin
from test_polza_profiles import source
from test_polza_studio import ADMIN, BASE, MODEL, NOW, catalog, counts, policy, studio, wire


def save(c, model=MODEL):
    row = c.get(ADMIN).json()["models"][model]
    response = c.put(ADMIN, json=dict(model=model, enabled=True, plans=["plus"], revision=row["revision"]))
    assert response.status_code == 200
    saved = response.json()
    assert saved["enabled"] and saved["current"] and saved["plans"] == ["plus"]
    return saved


def runtime(monkeypatch, fake):
    monkeypatch.setenv("IZO_POLZA_STUDIO_ENABLED", "1")
    monkeypatch.setenv("IZO_POLZA_STUDIO_UNIX_SOCKET", wire.SOCKET)
    monkeypatch.setattr(polza_admin, "Relay", lambda _: fake)


def test_cold_publication_to_result_and_restart(studio):
    client, who, fake = studio
    with client() as c:
        save(c)
    original, probes = fake.probe, []

    async def slow(key):
        probes.append(1)
        await asyncio.sleep(2.15)
        return await original(key)

    fake.probe = slow
    who["internal_user_id"] = "web-session-A"
    headers = {"X-IZO-Studio-Owner": who["internal_user_id"]}
    with client() as c, ThreadPoolExecutor(max_workers=2) as pool:
        assert c.get(BASE + "/offers").status_code == 409
        reads = list(pool.map(lambda _: c.get(BASE + "/offers", headers=headers), range(2)))
        assert all(r.status_code == 200 and "no-store" in r.headers["cache-control"] for r in reads)
        assert reads[0].json() == reads[1].json()
        offer, = reads[0].json()["items"]
        assert offer["model"] == MODEL and offer["tokens"] == 6 and probes == [1]
        assert counts() == (0, 0, 100) and not fake.sends
        body = dict(model=MODEL, prompt="Cup", quote=offer["quote"])
        first = c.post(BASE + "/generate", json=body, headers=headers).json()
        assert first["status"] == "processing"

    with client() as c:
        c.headers.update(headers)
        assert c.post(BASE + "/generate", json=body).json()["id"] == first["id"]
        result = c.post(BASE + "/poll/" + first["id"]).json()
        assert result["status"] == "completed"
        assert c.get(BASE + "/history").json()["items"] == [result]
        assert c.get(BASE + "/file/" + result["files"][0]).content.startswith(b"glTF")
    assert probes == [1] and fake.sends == 1 and counts() == (1, 1, 94)


@pytest.mark.parametrize("plan,visible", [("PLUS", True), ("Plus", True), ("mini", False), ("unknown", False)])
def test_trusted_plan_case_and_denial_before_probe(studio, plan, visible):
    client, _, fake = studio
    original, reads = fake.probe, []

    async def probe(key):
        reads.append(1)
        return await original(key)

    fake.probe = probe
    with client() as c:
        save(c)
        with closing(main.db()) as conn, conn:
            conn.execute("UPDATE users SET plan=? WHERE id='A'", (plan,))
        payload = c.get(BASE + "/offers").json()
        assert bool(payload["items"]) is visible
        assert bool(payload.get("lockedItems")) is (plan == "mini")
        if not visible:
            body = dict(model=MODEL, prompt="Cup", quote="0"*64)
            assert c.post(BASE + "/generate", json=body).status_code == 403
    assert len(reads) == int(visible or plan == "mini") and counts() == (0, 0, 100) and not fake.sends


def test_recheck_publication_after_probe(studio):
    client, _, fake = studio
    original = fake.probe

    async def revoke(key):
        with closing(main.db()) as conn, conn:
            conn.execute("UPDATE users SET plan='mini' WHERE id='A'")
        return await original(key)

    fake.probe = revoke
    with client() as c:
        save(c)
        assert c.get(BASE + "/offers").json()["items"] == []
    assert not fake.sends and counts() == (0, 0, 100)


@pytest.mark.parametrize("limit,reason", [(None, "подтвердить"), ("0", "лимита"), ("6.00", "лимита")])
def test_admin_diagnostics_and_safe_failure_then_recovery(studio, monkeypatch, limit, reason):
    client, _, fake = studio
    original = fake.probe

    async def failed(key):
        if limit is None:
            raise TimeoutError
        return {**await original(key), "keyUsageRub": {"limit_remaining": limit}}

    runtime(monkeypatch, fake)
    fake.probe = failed
    with client() as c:
        saved = save(c)
        assert reason in saved["blockedBy"]
        assert c.get(ADMIN).json()["models"][MODEL] == saved
        response = c.get(BASE + "/offers")
        assert response.status_code == 503 and response.json() == {"detail": "GENERATION_UNAVAILABLE"}
        body = dict(model=MODEL, prompt="Cup", quote=policy.public(saved["quote"], "A")["quote"])
        assert c.post(BASE + "/generate", json=body).status_code == 503
    fake.probe = original
    with client() as c:
        row = c.get(ADMIN).json()["models"][MODEL]
        assert row["revision"] == saved["revision"] and not row["blockedBy"]
        assert c.get(BASE + "/offers").json()["items"][0]["quote"] == body["quote"]
    assert not fake.sends and counts() == (0, 0, 100)


def test_catalog_to_video_only_affordable_profile_is_offered(studio, monkeypatch):
    client, _, fake = studio
    runtime(monkeypatch, fake)
    monkeypatch.setenv("IZO_POLZA_VIDEO_SALES_ENABLED", "1")
    monkeypatch.setenv("IZO_POLZA_STUDIO_VIDEO_ENABLED", "1")
    cheap, expensive = source("video"), source("video")
    expensive["id"] = "fixture/expensive"
    expensive["top_provider"]["pricing"]["per_request"] = "101"

    def models(request):
        assert request.method == "GET" and "authorization" not in request.headers
        return httpx.Response(200, json={"data": [cheap, expensive]})

    rows = asyncio.run(catalog.fetch_private_catalog(transport=httpx.MockTransport(models)))
    with closing(main.db()) as conn, conn:
        catalog.save_refreshed(conn, rows, now=NOW)

    sent = []

    async def submit(job):
        sent.append((job["model"], job["mode"]))
        return dict(id="gen_12345678", model=job["model"], object="media.generation",
                    data=[{"url": "fixture"}], status="completed", usage={"cost_rub": "1.21"})

    async def download(*_):
        return b"0000ftypmoovmdat" + bytes(40)

    fake.submit, fake.download = submit, download
    with client() as c:
        assert not save(c, cheap["id"])["blockedBy"]
        assert "лимита" in save(c, expensive["id"])["blockedBy"]
        offer, = c.get(BASE + "/offers").json()["items"]
        assert offer["model"] == cheap["id"] and offer["tokens"] == 5
        assert counts() == (0, 0, 100)
        body = dict(model=cheap["id"], prompt="Cloud", quote=offer["quote"])
        job = c.post(BASE + "/generate", json=body).json()
        assert job["status"] == "completed" and job["settled"] and job["tokens"] == 2
        assert c.post(BASE + "/generate", json=body).json() == job
        assert c.get(BASE + "/history").json()["items"] == [job]
        assert c.get(BASE + "/file/" + job["files"][0]).content[4:8] == b"ftyp"
    assert sent == [(cheap["id"], "studio_text_to_video")] and counts() == (1, 1, 98)


def test_locked_catalogue_two_real_shaped_accounts_preserves_admission(studio):
    import json
    from test_polza_studio import HEAD
    client, who, fake = studio
    with client() as c:
        save(c)
        with closing(main.db()) as conn, conn:
            conn.execute("INSERT INTO admin_settings(key,value_json,updated_at) VALUES (?,?,?) "
                         "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                         ("tariffs", json.dumps({"plus": {"title": "Учебный Плюс"}}), NOW))
        allowed = c.get(BASE + "/offers")
        own, = allowed.json()["items"]
        assert own["model"] == MODEL and len(own["quote"]) == 64
        assert not allowed.json().get("lockedItems")
        who.update(internal_user_id="B", legacy_user_id="B")
        headers = HEAD | {"X-IZO-Studio-Owner": "B"}
        lower = c.get(BASE + "/offers", headers=headers)
        assert lower.status_code == 200 and "no-store" in lower.headers["cache-control"]
        assert lower.json()["items"] == []
        locked, = lower.json()["lockedItems"]
        assert locked == {"name": own["name"], "kind": own["kind"], "requiredPlans": ["plus"],
                          "requiredPlanLabels": {"plus": "Учебный Плюс"}, "availability": "plan_locked"}
        assert c.post(BASE + "/generate", headers=headers, json={
            "model": MODEL, "prompt": "Cup", "quote": own["quote"]}).status_code == 403
        assert c.get(BASE + "/offers").status_code == 409
        assert counts() == (0, 0, 100) and not fake.sends
        with closing(main.db()) as conn:
            assert conn.execute("SELECT token_balance FROM users WHERE id='B'").fetchone()[0] == 100
        who.update(internal_user_id="A", legacy_user_id="A")
        row = c.get(ADMIN).json()["models"][MODEL]
        assert c.put(ADMIN, json=dict(model=MODEL, enabled=False, plans=["plus"], revision=row["revision"])).status_code == 200
        who.update(internal_user_id="B", legacy_user_id="B")
        assert c.get(BASE + "/offers", headers=headers).json() == {"items": []}
