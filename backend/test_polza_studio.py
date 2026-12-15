"""Synthetic Polza studio, temporary DB, real IZO accounting, no external traffic."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import struct
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

import main
from app.api.routers.polza_admin import create_polza_admin_router
from app.api.routers.polza_studio import create_studio_router
from app.integrations import polza_studio as wire
from app.services import polza_studio as policy, polza_catalog as catalog

MODEL = "tripo3d/h3.1"
BASE = "/api/polza/studio"
ADMIN = "/api/admin/polza/studio-policy"
HEAD = {"X-IZO-Studio-Owner": "A", "Idempotency-Key": "test-command-001"}
NOW = datetime.now(timezone.utc).isoformat()


def catalog_rows(price="6.01"):
    row = {"modelType":"3d", "upstreamId":MODEL, "id":"polza:"+MODEL, "name":"Tripo"}
    record = {"type":"3d", "id":MODEL, "endpoints":["/api/v1/media"], "top_provider":{
        "name":"falai","parameters":{"prompt":{"required":True,"max_length":1024},
            "quad":{"default":False},"texture":{"default":True},"pbr":{"default":True},
            "geometry_quality":{"default":"standard"},"texture_quality":{"default":"standard"}}, "pricing":{"currency":"RUB","tiers":[{"conditions":[], "cost_rub":price}]}}}
    return policy.enrich({"data":[record]}, [row])


class Fake:
    sends = 0
    lose = False

    async def ready(self):
        return True

    async def video_modes(self):
        return {"text": True, "frame": True}

    async def submit(self, job):
        self.sends += 1
        if self.lose:
            raise TimeoutError
        return dict(id="gen_12345678", model=MODEL, object="media.generation", status="processing")

    async def status(self, ident):
        return dict(id=ident, model=MODEL, object="media.generation", status="completed",
                    data=[{"url":"fixture"}], usage={"cost_rub":"6.01"})

    async def download(self, ident, index):
        triangle = struct.pack("<9f",0,0,0,1,0,0,0,1,0)
        scene = {"asset":{"version":"2.0"},"meshes":[{"primitives":[{"attributes":{"POSITION":0}}]}],
                 "buffers":[{"byteLength":36}],"bufferViews":[{"buffer":0,"byteLength":36}],
                 "accessors":[{"bufferView":0,"componentType":5126,"count":3,"type":"VEC3",
                               "min":[0,0,0],"max":[1,1,0]}],"nodes":[{"mesh":0}],"scenes":[{"nodes":[0]}],"scene":0}
        payload = json.dumps(scene).encode()
        payload += b" "*(-len(payload)%4)
        return (struct.pack("<4sIIII",b"glTF",2,28+len(payload)+len(triangle),len(payload),0x4E4F534A)
                +payload+struct.pack("<II",len(triangle),0x004E4942)+triangle)


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setattr(main,"DB_PATH",tmp_path/"test.sqlite")
    monkeypatch.delenv("IZO_POLZA_STUDIO_ENABLED", raising=False)
    main.init_db()
    with closing(main.db()) as conn, conn:
        for uid,plan in (("A","plus"),("B","mini")):
            conn.execute("INSERT INTO users (id,language,role,plan,token_balance,created_at,last_login_at) VALUES (?,?,?,?,?,?,?)",
                         (uid,"ru","user",plan,100,NOW,NOW))
        catalog.save_refreshed(conn,catalog_rows(),now=NOW)
    fake=Fake()
    identity={"legacy_user_id":"A","internal_user_id":"A"}

    def trusted(_request):
        return identity

    def admin(_request):
        if identity["internal_user_id"]!="A":
            raise HTTPException(403)
        return identity

    async def probe(_key):
        return {"verified":True, "balanceRub":{"amount":"100","available":"100"},
                "keyUsageRub":{"limit_remaining":None}}

    def economy():
        return {"tokenRub":2}

    def client():
        app=FastAPI()
        deps=SimpleNamespace(require_admin=admin,db=main.db,record_audit=lambda *a,**k:None,
                             openrouter_economy_settings=economy,secret_get=lambda _:None)
        app.include_router(create_polza_admin_router(deps),prefix="/api/admin")
        app.include_router(create_studio_router(main.db,trusted,lambda _:None,main.charge_generation_tokens,
                           economy,lambda:"synthetic",lambda:tmp_path/"results",lambda _:fake,probe))
        return TestClient(app,headers=HEAD)
    return client,identity,fake


def enable(c):
    entry=c.get(ADMIN).json()["models"][MODEL]
    assert entry["quote"]["retail"]=="10.02" and entry["quote"]["tokens"]==6
    change=dict(model=MODEL,plans=["plus"],enabled=True,revision=entry["revision"])
    assert c.put(ADMIN,json=change).status_code==200
    assert c.put(ADMIN,json=change).status_code==409
    offer=c.get(BASE+"/offers").json()["items"][0]
    return {"model":MODEL,"prompt":"Ceramic cup","quote":offer["quote"]}


def counts():
    with closing(main.db()) as conn:
        return (conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
                conn.execute("SELECT COUNT(*) FROM token_ledger WHERE reason='generation'").fetchone()[0],
                conn.execute("SELECT token_balance FROM users WHERE id='A'").fetchone()[0])


def test_admin_to_file_and_replay(studio):
    client,who,fake=studio
    with client() as c:
        assert c.get(BASE+"/offers").json()["items"]==[]
        body=enable(c)
        assert counts()==(0,0,100)
        first=c.post(BASE+"/generate",json=body)
        assert first.status_code==200,first.text
        ident=first.json()["id"]
    with client() as c:
        assert c.post(BASE+"/generate",json=body).json()["id"]==ident
        result=c.post(BASE+"/poll/"+ident).json()
        assert result["status"]=="completed"
        assert c.get(BASE+"/history").json()["items"]==[result]
        file=BASE+"/file/"+result["files"][0]
        assert c.get(file).content[:4]==b"glTF"
        who.update(internal_user_id="B",legacy_user_id="B")
        assert c.get(ADMIN).status_code==403
        assert c.get(file).status_code==404
        assert c.get(BASE+"/history").status_code==409
        c.headers["X-IZO-Studio-Owner"]="B"
        assert c.get(BASE+"/offers").json()["items"]==[]
        assert c.post(BASE+"/generate",json=body).status_code==403
        assert c.get(BASE+"/history").json()["items"]==[]
    assert fake.sends==1 and counts()==(1,1,94)


def test_lost_submission_no_repeat(studio):
    client,_,fake=studio
    fake.lose=True
    with client() as c:
        body=enable(c)
        for _ in range(2):
            assert c.post(BASE+"/generate",json=body).json()["status"]=="review"
        assert c.post(BASE+"/generate",json=body|{"prompt":"changed"}).status_code==409
    assert fake.sends==1 and counts()==(1,1,94)


def test_stale_price_without_charge(studio):
    client,_,fake=studio
    with client() as c:
        body=enable(c)
        with closing(main.db()) as conn,conn:
            catalog.save_refreshed(conn,catalog_rows("6.02"),now=NOW)
        assert not c.get(BASE+"/offers").json()["items"]
        assert c.post(BASE+"/generate",json=body).status_code==403
        assert not c.get(ADMIN).json()["models"][MODEL]["current"]
    assert fake.sends==0 and counts()==(0,0,100)


def test_concurrent_requests(studio):
    client,_,fake=studio
    with client() as c:
        body=enable(c)
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses=list(pool.map(lambda _:c.post(BASE+"/generate",json=body),range(2)))
        assert responses[0].json()["id"]==responses[1].json()["id"]
    assert fake.sends==1 and counts()==(1,1,94)


def test_fixed_routes(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/"ops/docker/dev"))
    from polza_studio_relay import validate
    for model in (MODEL,"qwen/image-2","suno/sounds"):
        profile={"route":"falai" if model==MODEL else "mie","defaults":{}}
        payload=wire.body({"model":model,"cost":"3.5","profile":profile},"test")
        validate(json.dumps(payload).encode())
        payload["input"]["extra"]=True
        with pytest.raises(ValueError):
            validate(json.dumps(payload).encode())
    assert "studioCostRub" not in catalog_rows("-1")[0]
    assert wire.extension("music",b"ID3"+bytes(100))=="mp3"
    with pytest.raises(ValueError):
        wire.extension("3d",b"not a mesh"*12)


@pytest.mark.parametrize("kind,model", [("music","suno/sounds"),("image","qwen/image-2")])
def test_dynamic_fixed_price(kind,model):
    record = {"id":model,"type":kind,"endpoints":["/api/v1/media"],
              "top_provider":{"name":"mie","pricing":{"currency":"RUB","per_request":"2.00"},
                              "parameters":{"prompt":{"required":True,"max_length":600}}}}
    def refresh():
        row={"id":"polza:"+model,"upstreamId":model,"modelType":kind}
        return policy.enrich({"data":[record]},[row])[0]
    assert refresh()["studioCostRub"]=="2.00"
    record["top_provider"]["pricing"]["per_second"]="1"
    assert "studioCostRub" not in refresh()
    del record["top_provider"]["pricing"]["per_second"]
    record["top_provider"]["parameters"]["extra"]={"required":True}
    assert "studioCostRub" not in refresh()


def test_video_requires_access_and_exact_frame(studio,monkeypatch):
    from app.services import polza_video_runtime
    import base64
    from io import BytesIO
    from decimal import Decimal
    from PIL import Image
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/"ops/docker/dev"))
    from polza_studio_relay import validate
    client,_,fake=studio
    sale=SimpleNamespace(supplier=SimpleNamespace(clip_rub=Decimal("1.62")),credits=5,public=lambda:{"priceRub":"5"})
    monkeypatch.setattr(polza_video_runtime,"resolve_sale",lambda conn,owner:sale)
    monkeypatch.setenv("IZO_POLZA_STUDIO_I2V_ENABLED","1")
    monkeypatch.delenv("IZO_POLZA_VIDEO_SALES_ENABLED",raising=False)
    row={"id":"polza:"+policy.VIDEO,"upstreamId":policy.VIDEO,"modelType":"video","studioImageInput":True}
    with closing(main.db()) as conn,conn:
        catalog.save_refreshed(conn,[row],now=NOW)
    stream=BytesIO()
    Image.new("RGB",(32,32),"blue").save(stream,"PNG")
    frame="data:image/png;base64,"+base64.b64encode(stream.getvalue()).decode()
    sent=[]
    async def submit(job):
        payload=wire.body(job["price"],job["prompt"],job["frame"])
        validate(json.dumps(payload).encode())
        sent.append(payload)
        return dict(id="gen_12345678", model=policy.VIDEO, object="media.generation", status="processing")
    fake.submit=submit
    with client() as c:
        assert not c.get(BASE+"/offers").json()["items"]
        monkeypatch.setenv("IZO_POLZA_VIDEO_SALES_ENABLED","1")
        offer,=c.get(BASE+"/offers").json()["items"]
        assert offer["kind"]=="video"
        body=dict(model=policy.VIDEO,prompt="Moving clouds",quote=offer["quote"])
        assert c.post(BASE+"/generate",json=body).status_code==422
        assert counts()==(0,0,100)
        body["frame"]=frame
        first=c.post(BASE+"/generate",json=body).json()
        assert first["status"]=="processing"
    with client() as c:
        assert c.post(BASE+"/generate",json=body).json()==first
    assert len(sent)==1 and sent[0]["input"]["images"]==[frame]
    assert counts()==(1,1,95)


def test_mixed_studio_history_has_per_workspace_results_and_global_recovery(studio,tmp_path):
    client, identity, fake = studio
    from app.services import polza_studio_jobs as jobs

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
