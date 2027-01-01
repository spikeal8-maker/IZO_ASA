"""Bound work per request, including the second eligibility check after the health probe."""
import asyncio
from contextlib import closing
import json

import pytest
from fastapi import HTTPException

import main
from app.services import polza_studio_jobs as jobs
from app.services import polza_text_route as chat
from app.services import polza_video_runtime as video, polza_video_sale as sale
from test_polza_auto_prices import published
from test_polza_studio import ADMIN, BASE, MODEL, NOW, catalog, catalog_rows, counts, enable, policy, studio


def trace_catalog(statements):
    def trace(sql):
        if sql.lstrip().upper().startswith("SELECT") and catalog.CATALOG_SETTINGS_KEY in sql:
            statements.append(1)
    return trace


def test_chat_list_decodes_one_snapshot_and_refreshes_next_time(published):
    db, row = published
    reads = []
    db.set_trace_callback(trace_catalog(reads))
    ordinary, = chat.polza_chat_models(db, "mini")
    assert ordinary["available"] and len(reads) == 1
    assert not chat.polza_chat_models(db, "free")
    assert len(reads) == 2
    catalog.save_refreshed(db, [dict(row, pricingConditional=True)], now=NOW)
    reads.clear()
    assert not chat.polza_chat_models(db, "mini")
    assert len(reads) == 1


@pytest.mark.parametrize("change", ["none", "reprice", "revoke"])
def test_offers_use_two_fresh_catalog_reads(studio, monkeypatch, change):
    client, _, fake = studio
    with client() as c:
        enable(c)
    monkeypatch.setenv("IZO_POLZA_REFRESH_PUBLISHED_PRICES", "1")
    monkeypatch.setenv("IZO_POLZA_CHAT_CATALOG_ENABLED", "1")
    monkeypatch.delenv("POLZA_CHAT_RELAY_MODELS", raising=False)
    monkeypatch.setenv("IZO_POLZA_STUDIO_VIDEO_ENABLED", "1")
    monkeypatch.setenv("IZO_POLZA_STUDIO_I2V_ENABLED", "1")
    monkeypatch.setenv(video.SALES, "1")
    monkeypatch.setenv(video.ENABLE, "1")
    monkeypatch.setenv(video.ENV, video.SOCKET)
    monkeypatch.setattr(video, "_socket_ready", lambda: True)
    monkeypatch.setattr(video, "_ready_until", float("inf"))
    profile = dict(provider="mie", seconds=1, resolution="480p", aspect="16:9",
                   clipRub="1.62", maxKnownClipRub="3.0375")
    native = {"id": sale.MODEL, "modelType": "video", sale.OBSERVED_FIELD: profile,
              "upstreamId": policy.VIDEO, "studioImageInput": True}
    extras = [dict(id=f"polza:synthetic/{i}", upstreamId=f"synthetic/{i}", modelType="image",
                   studioCostRub="4", studioInput={"route": "fixture", "limit": 256}) for i in range(376)]
    connect = main.db
    with closing(connect()) as db, db:
        catalog.save_refreshed(db, [native, *catalog_rows(), *extras], now=NOW)
        rule = dict(enabled=True, plans=["plus"], retailRub="5.07", creditRub="2", supplierCapRub="3.5")
        sale.write_policy(db, sale.read_policy(db)[0], rule, now_iso=NOW, audit=lambda _: None)
    reads = []

    def counted():
        db = connect()
        db.set_trace_callback(trace_catalog(reads))
        return db

    async def ready():
        assert len(reads) == 1
        with closing(connect()) as db, db:
            if change == "reprice":
                catalog.save_refreshed(db, [native, *catalog_rows("9"), *extras], now=NOW)
            elif change == "revoke":
                db.execute("UPDATE users SET plan='free' WHERE id='A'")
        return True

    monkeypatch.setattr(main, "db", counted)
    fake.ready = ready
    with client() as c:
        response = c.get(BASE + "/offers")
        assert response.status_code == 200 and len(reads) == 2
        models = {q["model"] for q in response.json()["items"]}
        expected = {"none": {MODEL, policy.VIDEO}, "reprice": {policy.VIDEO}, "revoke": set()}
        assert models == expected[change]
    assert counts() == (0, 0, 100) and not fake.sends


def test_history_has_one_read_even_with_an_older_active_job(studio):
    with closing(main.db()) as db, db:
        for i in range(31):
            settings = dict(kind="image", model="fixture", tokens=3, files=[], private="hidden")
            db.execute("INSERT INTO jobs(id,user_id,mode,provider,status,progress,prompt_original,settings_json,created_at) "
                       "VALUES(?,?,?,?,?,0,'synthetic',?,?)",
                       (f"pzs_{i:040x}", "A", jobs.MODES["image"], "polza", "processing" if i == 0 else "completed",
                        json.dumps(settings), f"2026-02-01T10:{i:02}:00"))
    statements = []

    def connect():
        db = main.db()
        db.set_trace_callback(statements.append)
        return db

    for group, expected in ((None, 25), ("image", 26), ("music", 1)):
        statements.clear()
        history = jobs.history(connect, "A", group)
        assert len([s for s in statements if "FROM jobs" in s]) == 1
        assert len(history) == len({row["id"] for row in history}) == expected
        assert not any("private" in row for row in history)
        if group:
            assert history[-1]["status"] == "processing"
    assert jobs.history(connect, "B", "image") == []


def test_mixed_studio_history_has_per_workspace_results_and_global_recovery(studio,tmp_path):
    client, identity, fake = studio

    settled = {
        "tts": ("pzs_" + "a"*40, "mp3", -3),
        "3d": ("pzs_" + "b"*40, "glb", -5),
    }
    results=tmp_path/"results"
    results.mkdir()
    payloads={"tts":b"ID3"+bytes(100),"3d":asyncio.run(fake.download("synthetic",0))}
    for kind,(ident,ext,_) in settled.items():
        (results/f"{ident}-0.{ext}").write_bytes(payloads[kind])
    pending_key = "mixed-history-pending-key"
    active = jobs.job_id("A", pending_key)
    with closing(main.db()) as conn, conn:
        def add(ident, kind, user, status, created, names=()):
            record = dict(kind=kind, model="synthetic/"+kind, tokens=3, files=list(names), settled=status=="completed")
            conn.execute("INSERT INTO jobs(id,user_id,mode,provider,status,progress,prompt_original,settings_json,created_at) "
                         "VALUES(?,?,?,'polza',?,0,'synthetic',?,?)",
                         (ident, user, jobs.MODES[kind], status, json.dumps(record), created))
        for kind, (ident, ext, debit) in settled.items():
            add(ident, kind, "A", "completed", "2026-01-01", [f"{ident}-0.{ext}"])
            conn.execute("INSERT INTO token_ledger(id,user_id,delta,reason,meta_json,created_at) VALUES(?,?,?,'generation',?,?)",
                         (kind+"-receipt", "A", debit, json.dumps({"jobId":ident}), "2026-01-01"))
        for n in range(25):
            add("pzs_"+format(n,"040x"), "video", "A", "completed", "2026-01-02")
        add(active, "video", "A", "review", "2026-01-03")
        add("pzs_"+"c"*40, "tts", "B", "completed", "2026-01-04")

    with client() as c:
        assert not {row["kind"] for row in c.get(BASE+"/history").json()["items"]} & settled.keys()
        for group, kind in (("music","tts"), ("3d","3d")):
            r=c.get(BASE+"/history",params={"workspace":group},headers={"X-IZO-Pending":pending_key})
            assert r.status_code==200 and r.json()["accepted"] is True
            assert "no-store" in r.headers["Cache-Control"]
            locked, finished = r.json()["items"]
            assert locked["id"]==active and locked["status"]=="review", locked
            assert finished["id"]==settled[kind][0] and finished["settled"] and len(finished["files"])==1
            path=BASE+"/file/"+finished["files"][0]
            download=c.get(path)
            assert download.status_code==200 and download.content==payloads[kind]
            assert "private" in download.headers["Cache-Control"]
            identity.update(legacy_user_id="B",internal_user_id="B")
            assert c.get(path).status_code==404
            identity.update(legacy_user_id="A",internal_user_id="A")
        assert c.get(BASE+"/history",params={"workspace":"anything"}).status_code==422
        assert c.get(BASE+"/history",params={"workspace":"music"},headers={"X-IZO-Studio-Owner":"B"}).status_code==409

    with closing(main.db()) as conn:
        assert [row[0] for row in conn.execute("SELECT delta FROM token_ledger WHERE user_id='A' ORDER BY delta")]==[-5,-3]
    assert fake.sends==0 and identity["legacy_user_id"]=="A"


@pytest.mark.parametrize("auto_prices", ["0", "1"])
def test_one_admin_save_prices_one_model_and_keeps_revision_guard(studio, monkeypatch, auto_prices):
    monkeypatch.setenv("IZO_POLZA_REFRESH_PUBLISHED_PRICES", auto_prices)
    monkeypatch.setenv("IZO_POLZA_CHAT_CATALOG_ENABLED", "1")
    client, _, fake = studio
    extras = [dict(id=f"polza:synthetic/{i}", upstreamId=f"synthetic/{i}", modelType="image",
                   studioCostRub="4", studioInput={"route": "fixture", "limit": 256}) for i in range(374)]
    connect = main.db
    with closing(connect()) as db, db:
        catalog.save_refreshed(db, [*catalog_rows(), *extras], now=NOW)
    reads, costs = [], []
    original = policy.money

    def counted():
        db = connect()
        db.set_trace_callback(trace_catalog(reads))
        return db

    def observed(value):
        if value in ("6.01", "4"):
            costs.append(value)
        return original(value)

    monkeypatch.setattr(main, "db", counted)
    monkeypatch.setattr(policy, "money", observed)
    with client() as c:
        initial = c.get(ADMIN).json()["models"]
        assert len(initial) == len(costs) == 375
        row = initial[MODEL]
        for enabled, plans in ((True, ["free", "mini"]), (True, ["plus"]), (False, [])):
            change = dict(model=MODEL, enabled=enabled, plans=plans, revision=row["revision"])
            reads.clear()
            costs.clear()
            saved = c.put(ADMIN, json=change)
            assert saved.status_code == 200 and saved.json()["plans"] == plans
            assert len(reads) == 1 and costs == ["6.01"]
            stale = c.put(ADMIN, json=change)
            assert stale.status_code == 409 and stale.json()["detail"] == "POLZA_STUDIO_PRICE_CHANGED"
            fresh = c.get(ADMIN).json()["models"]
            row = fresh.pop(MODEL)
            assert saved.json() == row
            assert fresh == {k: v for k, v in initial.items() if k != MODEL}
        with closing(connect()) as db, db:
            catalog.save_refreshed(db, [*catalog_rows("9"), *extras], now=NOW)
        changed = c.put(ADMIN, json=dict(model=MODEL, enabled=True, plans=["plus"], revision=row["revision"]))
        assert changed.status_code == 409
        assert c.get(ADMIN).json()["models"][MODEL]["enabled"] is False
    assert counts() == (0, 0, 100) and not fake.sends


def test_removed_model_allows_revocation_but_cannot_be_republished(studio):
    client, _, fake = studio
    with client() as c:
        enable(c)
        previous = c.get(ADMIN).json()["models"][MODEL]
        with closing(main.db()) as db, db:
            catalog.save_refreshed(db, [], now=NOW)
        row = c.get(ADMIN).json()["models"][MODEL]
        assert row["enabled"] and not row["current"] and row["quote"] is None
        change = dict(model=MODEL, enabled=True, plans=["plus"], revision=previous["revision"])
        assert c.put(ADMIN, json=change).status_code == 409
        change.update(revision=row["revision"])
        unavailable = c.put(ADMIN, json=change)
        assert unavailable.status_code == 409
        assert unavailable.json()["detail"] == "POLZA_STUDIO_PRICE_UNCONFIRMED"
        revoked = c.put(ADMIN, json=dict(change, enabled=False, plans=[]))
        assert revoked.status_code == 200 and not revoked.json()["enabled"]
        assert revoked.json() == c.get(ADMIN).json()["models"][MODEL]
        assert not c.get(BASE + "/offers").json()["items"]
    assert counts() == (0, 0, 100) and not fake.sends


@pytest.mark.parametrize("direct_enabled", [False, True])
def test_new_studio_chat_cannot_shadow_existing_direct_rule(published, direct_enabled):
    from app.services import polza_retail_admin as retail

    db, row = published
    model = row["upstreamId"]
    model_id = row["id"]
    if not direct_enabled:
        rev, entries = retail.read_retail(db)
        retail.write_retail(db, revision=rev, model_id=model_id, entry=dict(entries[model_id], enabled=False),
                            actor={}, request=None, record_audit_fn=lambda *a, **k: None)
    previous = retail._read_saved(db)
    assert previous[1][model_id]["enabled"] is direct_enabled
    incoming = dict(row, modelType="chat", catalogChatRoute=False,
                    studioInput={"route": "fixture", "limit": 256}, studioCostRub="4")
    catalog.save_refreshed(db, [incoming], now=NOW)

    def economy():
        return {"tokenRub": 2}

    entry = policy.admin_rows(db, economy)[model]
    body = dict(model=model, revision=entry["revision"], enabled=True, plans=["mini"])
    before = db.total_changes
    with pytest.raises(HTTPException) as error:
        policy.publish_with_row(db, body, economy)
    assert (error.value.status_code, error.value.detail) == (409, "POLZA_STUDIO_PRICE_UNCONFIRMED")
    assert db.total_changes == before and not policy.setting(db, policy.KEY, {})
    assert retail._read_saved(db) == previous
    assert policy.admin_rows(db, economy)[model] == entry

    # Without a direct rule, the same Studio publication must survive a fresh read.
    db.execute("DELETE FROM admin_settings WHERE key=?", (retail.RETAIL_SETTINGS_KEY,))
    _, saved = policy.publish_with_row(db, body, economy)
    assert saved["enabled"] and saved["current"] and saved["plans"] == ["mini"]
    assert policy.admin_rows(db, economy)[model] == saved
