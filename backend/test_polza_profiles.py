"""Synthetic admin -> account -> isolated transport -> settlement, without network."""
import base64
import io
import json
import wave
from contextlib import closing
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image
import main
from test_polza_studio import studio, BASE, ADMIN, NOW, counts, catalog, policy, wire
from app.services import polza_profiles as profiles, polza_video_runtime as video


def data(mime,content):
    return "data:"+mime+";base64,"+base64.b64encode(content).decode()


def source(kind):
    params={} if kind in profiles.PATHS else {"prompt":{"required":True}}
    if kind=="3d":
        params={"image_url":{"required":True}}
    if kind=="video":
        params["images"]={"max":1}
    if kind=="tts":
        params={"voice":{"default":"Zephyr"},"prompt":{"required":True}}
    return dict(id="fixture/"+kind,type=kind,endpoints=["/api/v1/"+profiles.PATHS.get(kind,"media")],
                top_provider=dict(name="fixture",parameters=params,pricing=dict(currency="RUB",per_request="6")))


def publish(c,record):
    model=record["id"]
    row=dict(id="polza:"+model,upstreamId=model,modelType=record["type"],name=model)
    with closing(main.db()) as conn, conn:
        catalog.save_refreshed(conn,policy.enrich({"data":[record]},[row]),now=NOW)
    entry=c.get(ADMIN).json()["models"][model]
    assert c.put(ADMIN,json=dict(model=model,enabled=True,plans=["plus"],revision=entry["revision"])).status_code==200
    return c.get(BASE+"/offers").json()["items"]


@pytest.mark.parametrize("kind",["3d","image","video","music","embedding","classification","chat","stt","tts"])
def test_profile_route(studio,kind,monkeypatch):
    client,who,fake=studio
    root=Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root/"ops/docker/dev"))
    monkeypatch.syspath_prepend(str(root/"backend/app/services"))
    import polza_tool_transport as relay
    monkeypatch.setenv(video.ENABLE,"1")
    monkeypatch.setenv(video.ENV,video.SOCKET)
    monkeypatch.setattr(video,"_socket_ready",lambda:True)
    monkeypatch.setattr(video,"_ready_until",float("inf"))
    monkeypatch.setenv(video.SALES,"1")
    monkeypatch.setenv("IZO_POLZA_STUDIO_I2V_ENABLED","1")
    monkeypatch.setenv("IZO_POLZA_CHAT_CATALOG_ENABLED","1")
    monkeypatch.delenv("POLZA_CHAT_RELAY_MODELS",raising=False)
    if kind=="video":
        # A Studio-only installation has no native Grok consumer or socket.
        monkeypatch.setenv(video.ENABLE,"0")
        monkeypatch.setenv("IZO_POLZA_STUDIO_ENABLED","1")
        monkeypatch.setenv("IZO_POLZA_STUDIO_UNIX_SOCKET",wire.SOCKET)
        monkeypatch.setenv("IZO_POLZA_STUDIO_VIDEO_ENABLED","1")
    record=source(kind)
    image=io.BytesIO()
    Image.new("RGB",(4,4)).save(image,format="PNG")
    frame=data("image/png",image.getvalue())
    pcm=io.BytesIO()
    with wave.open(pcm,"wb") as w:
        w.setparams((1,2,16000,0,"NONE","NONE"))
        w.writeframes(bytes(320))
    mp3=b"ID3"+bytes(80)
    ident="gen_12345678"
    media=dict(model=record["id"],object="media.generation",id=ident)
    original=fake.download
    sent=[]

    async def download(ref,index):
        assert ref==ident and index==0
        if kind=="3d":
            return await original(ref,index)
        return dict(image=image.getvalue(),music=mp3,video=b"0000ftypmoovmdat"+bytes(40))[kind]

    async def request(path,*,payload):
        assert path=="/studio/run"
        upstream,mime,raw=relay.request(record,payload)
        assert upstream==record["endpoints"][0]
        if kind=="stt":
            assert b"data:audio/wav;base64," in raw and mime.startswith("multipart")
        else:
            body=json.loads(raw)
            assert body["model"]==record["id"]
            assert body["provider"]=={"only":["fixture"],"allow_fallbacks":False,"max_price":{"request":6}}
            if kind=="3d": assert body["input"]["image_url"]==frame
            if kind=="video": assert body["input"]["images"]==[frame]
            if kind=="tts": assert body["voice"]=="Zephyr" and body["input"]=="hello"
            if kind=="classification": assert body["questions"]["decision"]["instructions"]=="positive?"
        assert counts()==(1,0,95)
        sent.append(path)
        if kind not in profiles.PATHS:
            return dict(media,status="processing")
        return {"usage":{"cost_rub":"1.21"},**dict(
            tts={"audio":base64.b64encode(mp3).decode()},stt={"text":"heard"},
            embedding={"data":[{"embedding":[0.1,0.2]}]},classification={"answers":{"decision":{"noul":0.83}}},
            chat={"choices":[{"message":{"content":"yes"}}]})[kind]}

    async def status(ref):
        return dict(media,status="completed",data=[{"url":"fixture"}],usage={"cost_rub":"1.21"})

    gateway=wire.Relay("fixture")
    gateway.request=request
    fake.submit=gateway.submit
    fake.status=status
    fake.download=download
    with client() as c:
        offer,=publish(c,record)
        assert offer["tokens"]==5
        command=dict(model=record["id"],prompt="hello" if offer["promptRequired"] else "",quote=offer["quote"])
        if kind=="3d":
            assert c.post(BASE+"/generate",json=command).status_code==422
            command["uploads"]={"image_url":frame}
        if kind=="video":
            command["frame"]=frame
            async def no_frames():
                return {"text": True, "frame": False}
            with monkeypatch.context() as patch:
                patch.setattr(fake, "video_modes", no_frames)
                assert not c.get(BASE+"/offers").json()["items"][0]["frameAllowed"]
                assert c.post(BASE+"/generate",json=command).status_code==503
                assert counts()==(0,0,100)
            monkeypatch.setenv("IZO_POLZA_STUDIO_VIDEO_ENABLED","0")
            assert not c.get(BASE+"/offers").json()["items"]
            monkeypatch.setenv("IZO_POLZA_STUDIO_VIDEO_ENABLED","1")
            monkeypatch.setenv("IZO_POLZA_STUDIO_I2V_ENABLED","0")
            assert not c.get(BASE+"/offers").json()["items"][0]["frameAllowed"]
            assert c.post(BASE+"/generate",json=command).status_code==422
            monkeypatch.setenv("IZO_POLZA_STUDIO_I2V_ENABLED","1")
            monkeypatch.setenv(video.SALES,"0")
            assert not c.get(BASE+"/offers").json()["items"]
            assert c.post(BASE+"/generate",json=command).status_code==403
            monkeypatch.setenv(video.SALES,"1")
        if kind=="stt":
            command["uploads"]={"recording":data("audio/wav",pcm.getvalue())}
        if kind=="classification":
            command["question"]="positive?"
        assert counts()==(0,0,100)
        result=c.post(BASE+"/generate",json=command).json()
        assert result["status"] in ("processing","completed"),result
    with client() as c:
        if result["status"]=="processing":
            with ThreadPoolExecutor(max_workers=2) as pool:
                results=list(pool.map(lambda _:c.post(BASE+"/poll/"+result["id"]).json(),range(2)))
            assert results[0]==results[1]
        job=c.post(BASE+"/generate",json=command).json()
        assert job["status"]=="completed" and job["settled"] and job["tokens"]==2
        assert job["retailRub"]=="2.02" and counts()==(1,1,98) and len(sent)==1
        assert c.get(BASE+"/history").json()["items"]==[job]
        assert frame not in str(job)
        if job["files"]:
            assert c.get(BASE+"/file/"+job["files"][0]).status_code==200
        else:
            assert job["answer"]
        who.update(internal_user_id="B",legacy_user_id="B")
        c.headers.update({"X-IZO-Studio-Owner":"B"})
        assert not c.get(BASE+"/history").json()["items"] and not c.get(BASE+"/offers").json()["items"]
        assert c.post(BASE+"/generate",json=command).status_code==403


@pytest.mark.parametrize("reply,status,balance",[
    ({"rejected":True},"failed",100),({}, "review",95),
    ({"usage":{"cost_rub":"7"},"data":[{"embedding":[1]}]},"review",95),
    ({"usage":{"cost_rub":"1","cost":"2"},"data":[{"embedding":[1]}]},"review",95)])
def test_receipt(studio,reply,status,balance):
    client,_,fake=studio
    async def submit(job):
        fake.sends+=1
        return reply
    fake.submit=submit
    with client() as c:
        offer,=publish(c,source("embedding"))
        command=dict(model=offer["model"],prompt="abc",quote=offer["quote"])
        for _ in range(2):
            assert c.post(BASE+"/generate",json=command).json()["status"]==status
        assert counts()==(1,0,balance) and fake.sends==1


def test_duration_and_specificity():
    item=source("video")
    item["top_provider"]["parameters"].update(duration={"default":5},sound={"default":True})
    item["top_provider"]["pricing"]=dict(currency="RUB",unitParam="duration",tiers=[
        dict(conditions=[],cost_rub="1"),dict(conditions=["sound=true"],cost_rub="2.01")])
    assert profiles.compile_profile(item)[1]=="10.05000000"
    item["top_provider"]["pricing"]["per_unknown"]="1"
    with pytest.raises(ValueError):
        profiles.compile_profile(item)


def test_supplier_version_alias(tmp_path):
    from app.integrations import polza_tools
    job=dict(kind="classification",model="typesafe/jev",price={"cost":"1"})
    response=dict(model="jev-1.13.0",usage={"cost_rub":"0.0115"},answers={"decision":{"noul":0.97}})
    assert polza_tools.direct(response,job,tmp_path)["answer"]=="0.97"
    with pytest.raises(ValueError):
        polza_tools.direct(response | {"model":"unrelated"},job,tmp_path)


def test_review_recovery(studio):
    client,_,fake=studio
    fake.lose=True
    with client() as c:
        offer,=publish(c,source("embedding"))
        command=dict(model=offer["model"],prompt="abc",quote=offer["quote"])
        job=c.post(BASE+"/generate",json=command).json()
        assert job["status"]=="review" and counts()==(1,0,95)
        with closing(main.db()) as db,db:
            db.execute("UPDATE jobs SET status='submitting',created_at='2001-01-01' WHERE id=?",(job["id"],))
        recovered=c.post(BASE+"/poll/"+job["id"]).json()
        assert recovered["status"]=="review"
        assert c.get(BASE+"/history",headers={"X-IZO-Pending":"test-command-001"}).json()["accepted"]
        body=dict(id=job["id"],reference="RECEIPT-001",supplierCostRub="0")
        for fresh in (True,False):
            response=c.post("/api/admin/polza/studio-review/undelivered",json=body)
            assert response.json()["changed"]==fresh
        assert counts()==(1,0,100) and fake.sends==1
        assert c.post(BASE+"/generate",json=command).json()["status"]=="failed"


def test_failed_with_spend(studio):
    client,_,fake=studio
    async def submit(job):
        return dict(id="gen_12345678",model=job["model"],status="failed",object="media.generation",usage={"cost_rub":"1"})
    fake.submit=submit
    with client() as c:
        offer,=publish(c,source("image"))
        command=dict(model=offer["model"],prompt="abc",quote=offer["quote"])
        job=c.post(BASE+"/generate",json=command).json()
        assert job["status"]=="review" and counts()==(1,0,95)
        url="/api/admin/polza/studio-review/undelivered"
        body=dict(id=job["id"],reference="RECEIPT-002",supplierCostRub="0")
        assert c.post(url,json=body).status_code==409
        assert c.post(url,json=body|{"supplierCostRub":"1"}).status_code==200
        assert counts()==(1,0,100)


def test_required_and_multiview():
    item=source("3d")
    params={key:{"required":True} for key in profiles.IMAGES[2:]}
    item["top_provider"].update(parameters=params,pricing=dict(currency="RUB",tiers=[
        dict(conditions=[],cost_rub="1"),dict(conditions=["has_multiview_images=true","input_images_count=3"],cost_rub="8")]))
    assert profiles.compile_profile(item)[1]=="8.00000000"
    item["type"]="image"
    with pytest.raises(ValueError):
        profiles.compile_profile(item)
    item=source("tts")
    item["top_provider"]["parameters"]["voice"]={"values":[]}
    assert profiles.extend({"data":[item]},[dict(upstreamId=item["id"],modelType="tts",id="polza:"+item["id"])])[0].get("studioInput") is None


def test_invalid_required_fields():
    for kind,params in [
        ("tts",{"language":{"required":True}}),
        ("image",{"n":{"min":2}}),
        ("image",{"max_images":{"max":0}}),
        ("music",{"uploadUrlList":{"min":3}}),
        ("music",{"uploadUrlList":{"max":1}}),
        ("3d",{key:{"required":True} for key in profiles.IMAGES}),
        ("video",{"videos":{"required":True},"images":{"min":2}}),
    ]:
        item=source(kind)
        item["top_provider"]["parameters"]=params
        with pytest.raises(ValueError):
            profiles.compile_profile(item)


def test_delivery_failure_review(studio):
    client,_,fake=studio
    async def submit(job):
        fake.sends+=1
        return await status("gen_12345678")
    async def status(ident):
        return dict(id=ident,model="fixture/image",status="completed",object="media.generation",
                    data=[{"url":"fixture"}],usage={"cost_rub":"1"})
    async def lost(*args):
        raise TimeoutError
    fake.submit=submit
    fake.status=status
    fake.download=lost
    with client() as c:
        offer,=publish(c,source("image"))
        command=dict(model=offer["model"],prompt="abc",quote=offer["quote"])
        job=c.post(BASE+"/generate",json=command).json()
        for state in ("processing","review","review"):
            assert c.post(BASE+"/poll/"+job["id"]).json()["status"]==state
        assert fake.sends==1 and counts()==(1,0,95)
        assert c.post("/api/admin/polza/studio-review/undelivered",json=dict(
            id=job["id"],reference="RECEIPT-003",supplierCostRub="1")).status_code==200
        assert counts()==(1,0,100)


def test_persistent_status_loss(studio):
    client,_,fake=studio
    async def submit(job):
        fake.sends+=1
        return dict(id="gen_12345678",model=job["model"],status="processing",object="media.generation")
    async def lost(ident):
        raise TimeoutError
    fake.submit=submit
    fake.status=lost
    with client() as c:
        offer,=publish(c,source("image"))
        command=dict(model=offer["model"],prompt="abc",quote=offer["quote"])
        job=c.post(BASE+"/generate",json=command).json()
        for _ in range(5):
            assert c.post(BASE+"/poll/"+job["id"]).status_code==503
    with client() as c:
        assert c.post(BASE+"/poll/"+job["id"]).json()["status"]=="review"
        assert c.post(BASE+"/generate",json=command).json()["status"]=="review"
        assert fake.sends==1 and counts()==(1,0,95)


def test_fixed_price_relay_ceiling(studio):
    from test_polza_studio import catalog_rows
    with closing(main.db()) as db,db:
        catalog.save_refreshed(db,catalog_rows("100001"),now=NOW)
        assert not policy.prices(db,lambda:{"tokenRub":1000})


@pytest.mark.parametrize("width",[1440,390])
def test_browser_tariffs_to_video(studio,monkeypatch,width):
    """Run explicitly against a local build and a harmless generated MP4 fixture."""
    import os
    clip=os.environ.get("IZO_VIDEO_SMOKE_MP4")
    if not clip:
        pytest.skip("Set IZO_VIDEO_SMOKE_MP4 to run browser acceptance")
    from app.api.routers import polza_admin
    client,who,fake=studio
    monkeypatch.setenv("IZO_POLZA_STUDIO_ENABLED","1")
    monkeypatch.setenv("IZO_POLZA_STUDIO_UNIX_SOCKET",wire.SOCKET)
    monkeypatch.setenv("IZO_POLZA_STUDIO_VIDEO_ENABLED","1")
    monkeypatch.setenv("IZO_POLZA_STUDIO_I2V_ENABLED","1")
    monkeypatch.setenv(video.SALES,"1")
    monkeypatch.setenv(video.ENABLE,"0")
    monkeypatch.setattr(polza_admin,"Relay",lambda _:fake)
    records,rows=[],[]
    for name,cost,duration in [("Amber","6",2),("Azure","9",6),("Coral","4",1)]:
        item=source("video")
        item["id"]="fixture/"+name.lower()
        item["top_provider"]["pricing"]["per_request"]=cost
        item["top_provider"]["parameters"]["duration"]={"default":duration}
        rows.append(dict(upstreamId=item["id"],id="polza:"+item["id"],name=name,modelType="video",group="video",currency="RUB"))
        records.append(item)
    with closing(main.db()) as conn, conn:
        catalog.save_refreshed(conn,policy.enrich({"data":records},rows),now=NOW)
    sends=[]

    async def submit(job):
        sends.append((job["model"],bool(job["frame"])))
        return dict(id="gen_12345678"+str(len(sends)),model=job["model"],object="media.generation",
                    data=[{"url":"fixture"}],status="completed",usage={"cost_rub":"1.21"})

    async def download(*_):
        return Path(clip).read_bytes()

    fake.submit=submit
    fake.download=download
    run_browser(client,who,"e2e-polza-batch.mjs",width)
    assert sends==[("fixture/azure",False),("fixture/amber",True)]
    assert counts()==(2,2,96)


def run_browser(client,who,script,width):
    import socket
    import subprocess
    import threading
    import time
    import uvicorn
    app=client().app

    @app.middleware("http")
    async def fake_session(request,call_next):
        actor=request.headers.get("x-test-actor")
        if actor not in ("admin","plus","mini") or ("/admin/" in request.url.path and actor!="admin"):
            from fastapi.responses import Response
            return Response(status_code=403)
        uid="B" if actor=="mini" else "A"
        who.update(internal_user_id=uid,legacy_user_id=uid)
        return await call_next(request)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(app,log_level="error",access_log=False))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            subprocess.run(["node",script,str(port),str(width)],
                           cwd=Path(__file__).resolve().parents[1]/"frontend",timeout=125,check=True)
        finally:
            server.should_exit=True
            thread.join(5)
