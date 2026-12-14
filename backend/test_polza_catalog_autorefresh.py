from contextlib import closing
from datetime import datetime, timedelta, timezone
import asyncio
import sqlite3

import pytest

from app.services import polza_catalog as cache

from app.services import polza_catalog_autorefresh as m

NOW=datetime(2026,12,11,20,45,tzinfo=timezone.utc)
def model(identifier="model/a",group="image"):
    return {"upstreamId":identifier,"group":group,"catalogObservationVersion":m.OBSERVATION_VERSION}
def clock(): return NOW

@pytest.fixture
def db(tmp_path):
    p=tmp_path/"test.sqlite"
    def connect(): return sqlite3.connect(p)
    with closing(connect()) as c,c:
        c.execute("CREATE TABLE admin_settings(key TEXT PRIMARY KEY,value_json TEXT,updated_at TEXT)")
    return connect

def state(db):
    with closing(db()) as c: return cache.catalog_state(c)

def saved(db,rows,*,when=NOW):
    with closing(db()) as c,c: return cache.save_refreshed(c,rows,now=when.isoformat())

def test_legacy_rows_refresh_even_if_new_and_preserve_unrelated_policy(db):
    saved(db,[{"upstreamId":"older"}])
    with closing(db()) as c,c: c.execute("INSERT INTO admin_settings VALUES('policy_fixture','sentinel','untouched')")
    async def fetch(): return [model("new/test","video")]
    assert asyncio.run(m.refresh_if_due(db,fetch,clock=clock))=="refreshed"
    assert state(db)["rows"]==[model("new/test","video")]
    with closing(db()) as c: assert c.execute("SELECT value_json FROM admin_settings WHERE key='policy_fixture'").fetchone()==("sentinel",)

def test_recent_legacy_snapshot_updates_observation_shape_only_once(db):
    saved(db,[{"upstreamId":"old","group":"image"}])
    calls = 0
    async def fetch():
        nonlocal calls
        calls += 1
        return [model("new")]
    assert asyncio.run(m.refresh_if_due(db,fetch,clock=clock))=="refreshed"
    assert asyncio.run(m.refresh_if_due(db,fetch,clock=clock))=="current"
    assert state(db)["revision"]==2
    assert calls==1

def test_fresh_valid_rows_make_no_call(db):
    saved(db,[model()])
    async def fetch(): pytest.fail("fresh catalog must not call supplier")
    assert asyncio.run(m.refresh_if_due(db,fetch,clock=clock))=="current"

@pytest.mark.parametrize("error",[True,False])
def test_failure_or_empty_never_discards_last_good_or_marks_it_bad(db,error):
    old=saved(db,[model()],when=NOW-timedelta(hours=5))
    async def fetch():
        if error: raise cache.PolzaCatalogError("POLZA_CATALOG_UNREACHABLE")
        return []
    assert asyncio.run(m.refresh_if_due(db,fetch,clock=clock))=="retry"
    assert state(db)==old

def test_concurrent_manual_refresh_is_never_overwritten(db):
    saved(db,[model()],when=NOW-timedelta(hours=5))
    async def fetch():
        saved(db,[model("manual/latest")])
        return [model("background/older")]
    assert asyncio.run(m.refresh_if_due(db,fetch,clock=clock))=="superseded"
    assert state(db)["rows"]==[model("manual/latest")]

def test_no_catalog_snapshot_bootstraps(db):
    async def fetch(): return [model()]
    assert asyncio.run(m.refresh_if_due(db,fetch,clock=clock))=="refreshed"
    assert state(db)["revision"]==1


def test_lifecycle_needs_opt_in_and_absolute_socket_and_owns_one_task(monkeypatch, db):
    monkeypatch.setenv(m.ENABLE, "1")
    monkeypatch.delenv(cache.CATALOG_SOCK_ENV, raising=False)
    assert m.start_if_configured(db, preserve_history=False) is False
    monkeypatch.setenv(cache.CATALOG_SOCK_ENV, "relative.sock")
    assert m.start_if_configured(db, preserve_history=False) is False
    monkeypatch.setenv(cache.CATALOG_SOCK_ENV, "/run/izo-polza-catalog/catalog.sock")
    monkeypatch.delenv(m.ENABLE)
    assert m.start_if_configured(db, preserve_history=False) is False
    monkeypatch.setenv(m.ENABLE, "1")
    assert m.start_if_configured(db, preserve_history=True) is False

    async def verify():
        started = asyncio.Event()
        stopped = asyncio.Event()
        calls = []

        async def watch(connect):
            calls.append(connect)
            started.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        monkeypatch.setattr(m, "run", watch)
        try:
            assert m.start_if_configured(db, preserve_history=False) is True
            assert m.start_if_configured(db, preserve_history=False) is True
            await asyncio.wait_for(started.wait(), timeout=1)
            assert calls == [db]
        finally:
            await m.OWNER.stop()
        assert stopped.is_set() and not m.OWNER.running

    asyncio.run(verify())


@pytest.mark.parametrize(("state", "seconds"), [("retry", 900), ("refreshed", 300), ("superseded", 300)])
def test_retry_cadence_is_bounded(monkeypatch, db, state, seconds):
    async def tick(connect):
        assert connect is db
        return state
    async def sleep(value):
        assert value == seconds
        raise asyncio.CancelledError
    monkeypatch.setattr(m, "refresh_if_due", tick)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(m.run(db, sleep=sleep))



def test_catalogue_db_does_not_run_on_event_loop(db):
    from threading import get_ident

    async def verify():
        event_thread = get_ident()
        connection_threads = []

        def connect():
            connection_threads.append(get_ident())
            return db()

        async def fetch():
            assert get_ident() == event_thread
            return [model()]

        assert await m.refresh_if_due(connect, fetch, clock=clock) == "refreshed"
        assert len(connection_threads) == 2 and event_thread not in connection_threads

    asyncio.run(verify())


def test_auto_recovers_recent_snapshot_after_manual_failure(db):
    saved(db, [model("older/catalogue")])
    with closing(db()) as c, c:
        cache.record_refresh_failure(c, "POLZA_CATALOG_UNREACHABLE", now=NOW.isoformat())

    async def fetch():
        return [model("new/catalogue")]

    assert asyncio.run(m.refresh_if_due(db, fetch, clock=clock)) == "refreshed"
    assert state(db)["rows"] == [model("new/catalogue")]
    assert state(db)["lastError"] is None



def test_preserved_runtime_needs_dual_opt_in_and_fixed_socket(monkeypatch, db):
    monkeypatch.setenv(m.ENABLE, "1")
    monkeypatch.setenv(cache.CATALOG_SOCK_ENV, m.PRESERVED_SOCKET)
    monkeypatch.delenv(m.PRESERVED_CACHE_ONLY, raising=False)
    assert m.start_if_configured(db, preserve_history=True) is False
    monkeypatch.setenv(m.PRESERVED_CACHE_ONLY, "1")
    monkeypatch.setenv(cache.CATALOG_SOCK_ENV, "/tmp/not-the-managed-socket.sock")
    assert m.start_if_configured(db, preserve_history=True) is False
    monkeypatch.setenv(cache.CATALOG_SOCK_ENV, m.PRESERVED_SOCKET)
    calls = []

    async def once(connect):
        calls.append(connect)
        async def fetch():
            return [model("provider/new")]
        assert await m.refresh_if_due(connect, fetch, clock=clock) == "refreshed"

    monkeypatch.setattr(m, "run", once)
    with closing(db()) as c, c:
        c.executescript('CREATE TABLE jobs (id TEXT,status TEXT); INSERT INTO jobs VALUES ("sealed","hold");')
        c.execute('INSERT INTO admin_settings VALUES ("retail_sentinel","unchanged","unchanged")')

    async def verify():
        assert m.start_if_configured(db, preserve_history=True)
        for _ in range(100):
            if not m.OWNER.running:
                break
            await asyncio.sleep(.01)
        assert not m.OWNER.running
        await m.OWNER.stop()

    asyncio.run(verify())
    assert calls == [db]
    assert state(db)["rows"] == [model("provider/new")]
    with closing(db()) as c:
        assert c.execute("SELECT id,status FROM jobs").fetchall() == [("sealed","hold")]
        assert c.execute("SELECT value_json FROM admin_settings WHERE key='retail_sentinel'").fetchone()==("unchanged",)
    with closing(m._catalogue_only_connection(db)) as c:
        with pytest.raises(sqlite3.DatabaseError):
            c.execute("SELECT * FROM jobs")
        with pytest.raises(sqlite3.DatabaseError):
            c.execute("UPDATE jobs SET status='changed'")
