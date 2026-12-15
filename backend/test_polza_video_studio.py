import asyncio
from dataclasses import replace
from decimal import Decimal
import json
import sqlite3
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
import pytest

from app.api.routers.polza_video import create_polza_video_router
from app.services.polza_video_offer import ExactVideoQuote
from app.services.polza_video_studio import MODEL, Sale, Studio

_PATH = "/api/video/polza"
_KEY = "pzv-" + str(UUID(int=1))
_BODY = {"model":MODEL,"mode":"text_to_video","duration":1,"resolution":"480p",
         "aspectRatio":"16:9","generateAudio":False,"prompt":"blue scene"}


@pytest.fixture
def app_video(tmp_path):
    path = tmp_path / "studio.sqlite"
    def db():
        return sqlite3.connect(path)
    with db() as c:
        c.executescript("""
        CREATE TABLE users(id TEXT PRIMARY KEY, balance INTEGER);
        CREATE TABLE jobs(id TEXT PRIMARY KEY,user_id TEXT,mode TEXT,provider TEXT,status TEXT,
          progress INTEGER,prompt_original TEXT,settings_json TEXT,created_at TEXT);
        CREATE TABLE generation_admissions(user_id TEXT,idempotency_key TEXT,request_fingerprint TEXT,
          job_id TEXT,response_json TEXT,created_at TEXT,PRIMARY KEY(user_id,idempotency_key));
        CREATE TABLE token_ledger(id TEXT PRIMARY KEY,user_id TEXT,delta INTEGER,reason TEXT,meta_json TEXT);
        CREATE TABLE generation_refunds(job_id TEXT PRIMARY KEY);
        INSERT INTO users VALUES ('u1',25),('u2',0);
        """)
    sale = Sale(ExactVideoQuote(Decimal("1.62"),Decimal("3.0375"),"a"*64),Decimal("2.50"),5)
    availability = {"sale":sale,"reserve":True,"fake_daily":False,"social":True}
    def price(c,user):
        return availability["sale"] if user in ("u1","u2") else None

    def reserve(c,user,user_id):
        if not availability["reserve"] or user[0] != user_id:
            raise HTTPException(409,"FIXTURE_VIDEO_SLOTS_FULL")

    def debit(c,user,credits,job_id,req,billing):
        if c.execute("SELECT balance FROM users WHERE id=?",(user,)).fetchone()[0] < credits:
            raise HTTPException(402,"Not enough tokens.")
        c.execute("UPDATE users SET balance=balance-? WHERE id=?",(credits,user))
        daily = 1 if availability["fake_daily"] else 0
        meta={"provider":req.provider,"jobId":job_id,"billing":billing,"daily_part":daily,"balance_part":credits}
        c.execute("INSERT INTO token_ledger VALUES (?, ?, ?, 'generation',?)",(job_id,user,-credits,json.dumps(meta)))
        return {"daily_part":daily,"balance_part":credits}

    def auth(req: Request):
        x=req.headers.get("x-test-owner")
        if not x:
            raise HTTPException(401,"Not signed in.")
        return {"legacy_user_id":x}

    app=FastAPI()
    def verify(_trusted):
        if not availability["social"]:
            raise HTTPException(403,"TEST_SOCIAL_BLOCK")

    studio=Studio(db,price,reserve,debit)
    availability["app_factory"] = lambda **kwargs: create_polza_video_router(studio,auth,verify,**kwargs)
    async def fixture_balance(_key):
        return {"verified": True, "keyUsageRub": {"limit_remaining": None},
                "balanceRub": {"amount": "20", "available": "20"}}
    app.include_router(availability["app_factory"](balance_key=lambda: "fixture-pza-base", balance_probe=fixture_balance))
    client=TestClient(app)
    assert client.get(_PATH+"/offer",headers={"x-test-owner":"u1"}).status_code==200
    return client,db,availability,sale


def _headers(sale,user="u1",key=_KEY):
    return {"x-test-owner":user,"Idempotency-Key":key,"X-IZO-Video-Quote":sale.public()["fingerprint"]}


def _counts(db):
    with db() as c:
        return tuple(c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                     for table in ("jobs","token_ledger","generation_admissions"))


def test_authenticated_quote_and_owner_replay_after_gate_goes_off(app_video):
    client,db,flags,sale=app_video
    assert client.get(_PATH+"/offer").status_code==401
    preview=client.get(_PATH+"/offer",headers={"x-test-owner":"u1"})
    assert preview.status_code==200 and preview.headers["cache-control"]=="no-store"
    assert preview.json()["priceRub"]=="2.5" and preview.json()["credits"]==5
    assert _counts(db)==(0,0,0)
    first=client.post(_PATH+"/generate",json=_BODY,headers=_headers(sale))
    assert first.status_code==200 and first.json()["id"].startswith("video_")
    flags["sale"]=None
    assert client.get(_PATH+"/offer",headers={"x-test-owner":"u1"}).status_code==503
    replay=client.post(_PATH+"/generate",json=_BODY,headers=_headers(sale))
    assert replay.status_code==200 and replay.json()==first.json()
    assert client.post(_PATH+"/generate",headers=_headers(sale,"u2"),json=_BODY).status_code==503
    assert client.post(_PATH+"/generate",headers=_headers(sale),json=dict(_BODY,prompt="other")).json()["detail"]=="POLZA_VIDEO_ATTEMPT_CONFLICT"
    assert _counts(db)==(1,1,1)
    with db() as c:
        assert c.execute("SELECT balance FROM users WHERE id='u1'").fetchone()==(20,)


def test_quote_price_change_and_full_gallery_are_no_charge(app_video):
    client,db,flags,sale=app_video
    flags["sale"]=replace(sale,retail_rub=Decimal("3.01"))
    reply=client.post(_PATH+"/generate",json=_BODY,headers=_headers(sale))
    assert reply.status_code==409 and reply.json()["detail"]=="POLZA_VIDEO_QUOTE_CHANGED"
    flags["reserve"]=False
    reply=client.post(_PATH+"/generate",json=_BODY,headers=_headers(flags["sale"]))
    assert reply.status_code==409 and reply.json()["detail"]=="FIXTURE_VIDEO_SLOTS_FULL"
    assert _counts(db)==(0,0,0)


def test_no_daily_allowance_and_debit_rolls_back(app_video):
    client,db,flags,sale=app_video
    low=client.post(_PATH+"/generate",json=_BODY,headers=_headers(sale,"u2"))
    assert low.status_code==402 and low.json()["detail"]=="POLZA_VIDEO_INSUFFICIENT_BALANCE"
    flags["fake_daily"]=True
    assert client.post(_PATH+"/generate",json=_BODY,headers=_headers(sale)).status_code==503
    assert _counts(db)==(0,0,0)
    with db() as c:
        assert c.execute("SELECT balance FROM users WHERE id='u1'").fetchone()==(25,)


@pytest.mark.parametrize("adjustment",[{"duration":8},{"duration":True},{"generateAudio":True},
    {"resolution":"720p"},{"model":"other/model"},{"prompt":"two\nlines"}])
def test_bad_public_shape_never_creates_jobs(app_video,adjustment):
    client,db,_,sale=app_video
    assert client.post(_PATH+"/generate",json=_BODY|adjustment,headers=_headers(sale)).status_code==422
    assert _counts(db)==(0,0,0)


def test_social_guard_still_blocks_new_purchase_but_not_accepted_owner_recovery(app_video):
    client,db,flags,sale=app_video
    first=client.post(_PATH+"/generate",json=_BODY,headers=_headers(sale))
    assert first.status_code==200
    flags["social"]=False
    repeated=client.post(_PATH+"/generate",json=_BODY,headers=_headers(sale))
    assert repeated.status_code==200 and repeated.json()==first.json()
    new=client.post(_PATH+"/generate",json=_BODY,headers=_headers(sale,key="pzv-"+str(UUID(int=2))))
    assert new.status_code==403 and new.json()["detail"]=="TEST_SOCIAL_BLOCK"
    cross=client.post(_PATH+"/generate",json=_BODY,headers=_headers(sale,"u2"))
    assert cross.status_code==403
    assert _counts(db)==(1,1,1)


def test_exact_supplier_funds_gate_leaves_accepted_responses_replayable(app_video):
    client, db, _, sale = app_video
    first = client.post(_PATH+"/generate", json=_BODY, headers=_headers(sale))
    assert first.status_code == 200 and _counts(db) == (1, 1, 1)
    studio = Studio(db, lambda *_: sale, lambda *_: pytest.fail("funds must be checked before storage"),
                    lambda *_: pytest.fail("funds must be checked before debit"))
    from app.services.polza_video_studio import Request, VideoStudioError
    seen = []
    def check_funds(quoted):
        seen.append(quoted)
        return Decimal("1.61") >= quoted
    with pytest.raises(VideoStudioError, match="POLZA_VIDEO_UNAVAILABLE"):
        studio.offer("u1", check_funds=check_funds)
    with pytest.raises(VideoStudioError, match="POLZA_VIDEO_UNAVAILABLE"):
        studio.submit("u1", Request(_BODY["prompt"]), key="pzv-"+str(UUID(int=2)),
                      quote_id=sale.public()["fingerprint"], check_funds=check_funds)
    replay = studio.submit("u1", Request(_BODY["prompt"]), key=_KEY,
                           quote_id=sale.public()["fingerprint"], check_funds=check_funds)
    assert replay == first.json()
    assert seen == [Decimal("1.62"), Decimal("1.62")]
    assert _counts(db) == (1, 1, 1)


def test_http_balance_check_gates_only_eligible_new_video_and_replays_accepted(app_video):
    _, db, flags, sale = app_video
    current = {"key": str(11), "available": "1.61", "limit": None, "reads": 0}
    async def fake_probe(_):
        current["reads"] += 1
        if current["key"] == str(12):
            await asyncio.sleep(2.15)  # First affordable offer must survive a cold probe.
        return {"verified": True, "keyUsageRub": {"limit_remaining": current["limit"]},
                "balanceRub": {"amount": "20", "available": current["available"]}}
    app = FastAPI()
    app.include_router(flags["app_factory"](balance_key=lambda: current["key"], balance_probe=fake_probe))
    with TestClient(app) as client:
        assert client.get(_PATH+"/offer").status_code == 401
        flags["sale"] = None
        assert client.get(_PATH+"/offer", headers={"x-test-owner":"u1"}).status_code == 503
        assert current["reads"] == 0
        flags["sale"] = sale
        assert client.get(_PATH+"/offer", headers={"x-test-owner":"u1"}).status_code == 503
        assert client.post(_PATH+"/generate", json=_BODY, headers=_headers(sale)).status_code == 503
        assert _counts(db) == (0, 0, 0) and current["reads"] == 1
        current.update(key="fixture-pza-limited", available="1.62", limit="1.61")
        assert client.get(_PATH+"/offer", headers={"x-test-owner":"u1"}).status_code == 503
        assert _counts(db) == (0, 0, 0)
        current.update(key=str(12), available="1.62", limit=None)
        offer = client.get(_PATH+"/offer", headers={"x-test-owner":"u1"})
        assert offer.status_code == 200 and offer.json()["priceRub"] == "2.5"
        first = client.post(_PATH+"/generate", json=_BODY, headers=_headers(sale))
        assert first.status_code == 200
        current.update(key=str(13), available="0")
        assert client.get(_PATH+"/offer", headers={"x-test-owner":"u1"}).status_code == 503
        assert client.post(_PATH+"/generate", json=_BODY, headers=_headers(sale,key="pzv-"+str(UUID(int=2)))).status_code == 503
        assert client.post(_PATH+"/generate", json=_BODY, headers=_headers(sale)).json() == first.json()
    assert _counts(db) == (1, 1, 1)
    assert current["reads"] == 4


def test_video_admission_refreshes_expired_health_without_user_repricing(app_video):
    from app.integrations.polza_health import ProviderHealth

    _, db, flags, sale = app_video
    current = {"tick": 100.0, "reads": 0}
    async def probe(_key):
        current["reads"] += 1
        return {"verified": True, "keyUsageRub": {"limit_remaining": None},
                "balanceRub": {"amount": "20", "available": "20"}}
    app = FastAPI()
    app.state.izo_polza_provider_health = ProviderHealth(clock=lambda: current["tick"])
    app.include_router(flags["app_factory"](balance_key=lambda: str(31), balance_probe=probe))
    with TestClient(app) as client:
        assert client.get(_PATH+"/offer", headers={"x-test-owner": "u1"}).status_code == 200
        assert current["reads"] == 1
        current["tick"] += 91
        changed_quote = {**_headers(sale), "X-IZO-Video-Quote": "0"*64}
        assert client.post(_PATH+"/generate", json=_BODY, headers=changed_quote).status_code == 409
        flags["sale"] = None
        assert client.post(_PATH+"/generate", json=_BODY, headers=_headers(sale)).status_code == 503
        assert current["reads"] == 1 and _counts(db) == (0, 0, 0)
        flags["sale"] = sale
        first = client.post(_PATH+"/generate", json=_BODY, headers=_headers(sale))
        assert first.status_code == 200 and current["reads"] == 2
        current["tick"] += 91
        assert client.post(_PATH+"/generate", json=_BODY, headers=_headers(sale)).json() == first.json()
        assert current["reads"] == 2
    assert _counts(db) == (1, 1, 1)
