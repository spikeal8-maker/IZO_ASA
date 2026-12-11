from asyncio import Event, create_task, run, sleep
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone, timedelta
import json
import sqlite3

import pytest

from app.services.polza_video_scheduler import Claim, TICK, claim_due, finish, run_worker


NOW=datetime(2026,12,11,18,55,0,tzinfo=timezone.utc)
def job(i): return "video_" + format(i,"032x")


@pytest.fixture
def ready(tmp_path):
    p=tmp_path/"scheduler.sqlite"
    def db():
        return sqlite3.connect(p,timeout=4)
    with closing(db()) as c, c:
        c.executescript("""
        CREATE TABLE jobs(id TEXT PRIMARY KEY,user_id TEXT,provider TEXT,mode TEXT,status TEXT,
          settings_json TEXT,created_at TEXT);
        CREATE TABLE generation_admissions(job_id TEXT,user_id TEXT);
        """)
        for i in range(1,5):
            settings='{' if i==4 else json.dumps({"polzaVideoAdmission":{"proof":"fixture"}})
            c.execute("INSERT INTO jobs VALUES (?,?,?,'text_to_video','queued',?,?)",
                      (job(i),"owner"+str(i),"openrouter" if i==3 else "polza",settings,
                       (NOW-timedelta(seconds=15-i)).isoformat()))
            c.execute("INSERT INTO generation_admissions VALUES (?,?)",(job(i),"owner"+str(i)))
    return db


def test_one_live_job_lease_while_distinct_paid_jobs_continue(ready):
    with ThreadPoolExecutor(max_workers=6) as pool:
        out=list(pool.map(lambda _:claim_due(ready,now=NOW,allow_job=lambda *_:True),range(6)))
    jobs=[c.job for c in out if c]
    assert set(jobs)=={job(1),job(2)} and len(jobs)==2
    assert claim_due(ready,now=NOW+timedelta(seconds=69),allow_job=lambda *_:True) is None
    old=next(c for c in out if c and c.job==job(1))
    restored=claim_due(ready,now=NOW+timedelta(seconds=71),allow_job=lambda *_:True)
    assert restored.job==old.job and restored.lease_id!=old.lease_id
    assert not finish(ready,old,state="awaiting_provider",now=NOW+timedelta(seconds=72))
    assert finish(ready,restored,state="unknown_hold",now=NOW+timedelta(seconds=72))
    forever=claim_due(ready,now=NOW+timedelta(days=1),allow_job=lambda *_:True)
    assert forever.job==job(2)


def test_manual_review_does_not_dispatch_and_poll_cooldown_does_not_starve(ready):
    first=claim_due(ready,now=NOW,allow_job=lambda _,j:j!=job(1))
    assert first.job==job(2)
    assert finish(ready,first,state="awaiting_provider",now=NOW)
    want=lambda _,j:j!=job(1)
    assert claim_due(ready,now=NOW+timedelta(seconds=4),allow_job=want) is None
    newer=claim_due(ready,now=NOW+timedelta(seconds=5),allow_job=want)
    assert newer.job==job(2)
    assert finish(ready,newer,state="receipt_review",now=NOW+timedelta(seconds=5))
    assert claim_due(ready,now=NOW+timedelta(days=1),allow_job=want) is None


def test_worker_advances_without_browser_then_cancels_only_its_task(ready):
    async def verify():
        called=[]
        done=Event()
        async def advance(owner,key):
            called.append((owner,key))
            return "receipt_review"
        def report(state):
            assert state=="receipt_review"
            if len(called)==2: done.set()
        worker=create_task(run_worker(ready,advance,allow_job=lambda *_:True,clock=lambda:NOW,on_state=report))
        unrelated=create_task(sleep(99))
        await done.wait()
        worker.cancel()
        with pytest.raises(__import__("asyncio").CancelledError): await worker
        assert not unrelated.done()
        unrelated.cancel()
        with pytest.raises(__import__("asyncio").CancelledError): await unrelated
        assert called==[("owner1",job(1)),("owner2",job(2))]
        assert claim_due(ready,now=NOW+timedelta(hours=1),allow_job=lambda *_:True) is None
    run(__import__("asyncio").wait_for(verify(),timeout=8))
