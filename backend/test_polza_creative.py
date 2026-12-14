"""Browser -> trusted studio routes -> real request encoder -> synthetic supplier."""
import base64
import json
import os
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

import main
from test_polza_profiles import run_browser, source
from test_polza_studio import ADMIN, BASE, NOW, catalog, counts, policy, studio, wire


def records():
    for name, kind in (("Echo","music"), ("Pulse","music"), ("Blend","music"), ("Voice","tts"),
                       ("Listen","stt"), ("Shape","3d"), ("Sculpt","3d")):
        row=source(kind)
        row["id"]="fixture/"+name.lower()
        params=row["top_provider"]["parameters"]
        if name=="Blend":
            params.clear()
            params["uploadUrlList"]={"min":2,"max":2,"required":True}
        if name=="Shape":
            params.clear()
            params["prompt"]={"required":True}
        if name=="Sculpt":
            params.clear()
            for angle in ("front","left","back"):
                params[angle+"_image_url"]={"required":True}
        yield row, dict(upstreamId=row["id"],id="polza:"+row["id"],name=name,modelType=kind,group=kind,currency="RUB")


@pytest.mark.parametrize("width",[1440,390])
@pytest.mark.skipif(os.getenv("IZO_CREATIVE_BROWSER")!="1", reason="Requires built frontend, ffmpeg and Playwright")
def test_creative_browser(studio,monkeypatch,width):
    root=Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root/"ops/docker/dev"))
    monkeypatch.syspath_prepend(str(root/"backend/app/services"))
    import polza_tool_transport as relay
    client,who,fake=studio
    audio=subprocess.check_output(["ffmpeg","-v","error","-f","lavfi","-i","sine=frequency=440:duration=2",
                                   "-f","mp3","pipe:1"],timeout=10)
    catalog_items,rows=zip(*records())
    lookup={item["id"]:item for item in catalog_items}
    with closing(main.db()) as conn, conn:
        catalog.save_refreshed(conn,policy.enrich({"data":list(catalog_items)},list(rows)),now=NOW)
    with client() as c:
        for model in lookup:
            entry=c.get(ADMIN).json()["models"][model]
            assert c.put(ADMIN,json=dict(model=model,enabled=True,plans=["plus"],revision=entry["revision"])).status_code==200
        assert len(c.get(BASE+"/offers").json()["items"])==len(lookup)
    sends=[]
    media={}
    original=fake.download
    usage={"cost_rub":"1.21"}

    async def request(path,*,payload):
        assert path=="/studio/run"
        model=payload["model"]
        item=lookup[model]
        upstream,_,body=relay.request(item,payload)
        assert upstream==item["endpoints"][0]
        sends.append(model.split("/")[1])
        if item["type"]=="stt":
            assert b"data:audio/wav;base64," in body
            return dict(text="Тестовая запись",usage=usage)
        decoded=json.loads(body)
        if item["type"]=="tts":
            assert decoded["voice"]=="Zephyr" and decoded["input"]=="Добрый вечер"
            return dict(audio=base64.b64encode(audio).decode(),usage=usage)
        inputs=decoded["input"]
        if model.endswith("pulse"):
            assert inputs["prompt"]=="Night train"
        if model.endswith("blend"):
            assert len(inputs["uploadUrlList"])==2 and all(v.startswith("data:audio/wav;") for v in inputs["uploadUrlList"])
        if model.endswith("sculpt"):
            assert set(inputs)=={"front_image_url","left_image_url","back_image_url"}
        ident="gen_12345678"+str(len(sends))
        result=dict(id=ident,model=model,object="media.generation")
        media[ident]=dict(result,status="completed",data=[{"url":"fixture"}]*(2 if item["type"]=="music" else 1),usage=usage)
        return dict(result,status="processing") if len(sends)==1 else media[ident]

    async def status(ident):
        return media[ident]

    async def download(ident,index):
        if lookup[media[ident]["model"]]["type"]=="3d":
            return await original(ident,index)
        return audio

    gateway=wire.Relay("fixture")
    gateway.request=request
    fake.submit=gateway.submit
    fake.status=status
    fake.download=download
    from app.services.phone_platform import phone_platform_manifest
    monkeypatch.setenv("IZO_POLZA_STUDIO_ENABLED","1")
    monkeypatch.setenv("IZO_POLZA_STUDIO_UNIX_SOCKET", wire.SOCKET)
    instance=client()
    instance.app.get("/api/phone/v1/platform")(phone_platform_manifest)
    run_browser(lambda: instance,who,"e2e-polza-creative.mjs",width)
    assert sends==["pulse","voice","listen","blend","shape","sculpt"]
    assert counts()==(6,6,88)
