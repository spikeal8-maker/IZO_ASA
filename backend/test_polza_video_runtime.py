from asyncio import sleep, run
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import json
import sqlite3
from subprocess import run as ffmpeg_run
from uuid import UUID

import httpx
import imageio_ffmpeg
import pytest

import main
from app.services.polza_video_offer import ExactVideoQuote
from app.services.polza_video_studio import Request, Sale, Studio
from app.services.polza_video_settlement import RECEIPT, tick
from app.integrations import polza_video_uds


SID="gen_88354243"
MOD="grok-imagine-video-1-5"



def test_actual_main_lifespan_advances_without_browser_and_never_uses_legacy(monkeypatch,tmp_path):
    stage=tmp_path/"polza-video-fixture.mp4"
    ffmpeg_run([imageio_ffmpeg.get_ffmpeg_exe(),"-nostdin","-hide_banner","-loglevel","error","-f","lavfi","-i",
                "color=c=blue:s=64x64:d=1:r=8","-an","-c:v","libx264","-pix_fmt","yuv420p",
                "-movflags","+faststart",str(stage)],check=True,timeout=12)
    fixture=stage.read_bytes()
    main.init_db()
    stamp=datetime.now(timezone.utc).isoformat()
    with closing(main.db()) as c,c:
        c.execute("INSERT INTO users (id,language,role,plan,token_balance,created_at,last_login_at) VALUES (?,?,?,?,?,?,?)",
                  ("worker-owner","ru","user","business",100,stamp,stamp))
    sale=Sale(ExactVideoQuote(Decimal("1.62"),Decimal("3.0375"),"a"*64),Decimal(5),7)
    studio=Studio(main.db,lambda *_:sale,main._video_storage_reservation,main.charge_generation_tokens)
    job=studio.submit("worker-owner",Request("blue ocean"),key="pzv-"+str(UUID(int=6)),
                      quote_id=sale.public()["fingerprint"])["id"]

    async def banned(*_,**__):
        pytest.fail("Legacy OpenRouter route was reached")
    monkeypatch.setattr(main,"poll_openrouter_video",banned)
    monkeypatch.setattr(main.energy_telemetry.POWER_TELEMETRY_WORKER,"start",lambda **_:None)
    monkeypatch.setattr(main,"start_bot_workers",lambda *_,**__:None)
    monkeypatch.setenv(main._pvr.ENABLE,"1")
    monkeypatch.setenv(polza_video_uds.ENV,polza_video_uds.SOCKET)
    monkeypatch.setattr(polza_video_uds.socket,"AF_UNIX",1,raising=False)
    main.OPENROUTER_SECRET_STORE.set("polza_api_key","pza_"+"worker_fixture_value")
    seen=[]
    def handler(req):
        seen.append((req.method,req.url.path))
        if req.url.path=="/readyz": return httpx.Response(204)
        assert req.headers["authorization"].startswith("Bearer pza_")
        if req.method == "POST":
            assert json.loads(req.content)["provider"]["max_price"] == {"request": 1.62}
        if req.url.path.startswith("/api/v1/media"):
            return httpx.Response(200,json={"id":SID,"object":"media.generation","model":MOD,"status":"completed",
                  "data":{"url":"https://s3.polza.ai/f/synthetic/out.mp4"},"usage":{"cost_rub":"1.62"}})
        assert req.url.path=="/artifact/"+SID
        return httpx.Response(200,headers={"content-type":"video/mp4"},content=fixture)
    def client(self,mime,*,key=True):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler),trust_env=False,
                                 headers={"Authorization":"Bearer "+self._key} if key else {})
    monkeypatch.setattr(polza_video_uds.PrivateVideoMedia,"_client",client)

    def fail_fast_db():
        conn=main.db()
        conn.execute("PRAGMA busy_timeout=1")
        return conn

    class ReadyOnly:
        async def ready(self):
            return True

    # Hold a real writer lock before the send intent: the scheduler must
    # receive the DB error, and the same job must still be dispatchable.
    with closing(main.db()) as lock:
        lock.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError,match="locked"):
            run(tick(fail_fast_db,"worker-owner",job,media=ReadyOnly(),directory=main.MEDIA,evict=lambda *_:None))
        lock.rollback()

    async def verify():
        # This is the app's original startup and shutdown transport; no generation poll from a browser.
        async with main.app.router.lifespan_context(main.app):
            assert main._pvr.POLZA_VIDEO_CONSUMER.running
            for _ in range(95):
                with closing(main.db()) as c:
                    row=c.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
                if row["status"]=="completed": break
                await sleep(0.10)
            assert row["status"]=="completed"
            display=main._video_job_payload(await main._refresh_video_job(row))
            assert display["videoUrl"]=="/api/video/media/"+job
            assert "polzaVideoAdmission" not in display
        assert not main._pvr.POLZA_VIDEO_CONSUMER.running
    run(verify())
    assert seen==[("GET","/readyz"),("POST","/api/v1/media"),("GET","/api/v1/media/"+SID),("GET","/artifact/"+SID)]
    assert (main.MEDIA/(job+".mp4")).read_bytes()==fixture
    with closing(main.db()) as c:
        costs=c.execute("SELECT delta,meta_json FROM token_ledger WHERE user_id='worker-owner' AND reason='generation'").fetchall()
        assert len(costs)==1 and costs[0]["delta"]==-7 and json.loads(costs[0]["meta_json"])[RECEIPT]["cost_rub"]=="1.62"
        assert c.execute("SELECT token_balance FROM users WHERE id='worker-owner'").fetchone()[0]==93
        saved=c.execute("SELECT user_id,settings_json FROM videos WHERE job_id=?",(job,)).fetchall()
        assert len(saved)==1 and saved[0]["user_id"]=="worker-owner" and "polzaVideoAdmission" not in saved[0]["settings_json"]


from test_video_generation_api import video_api


@pytest.mark.parametrize("failure",[httpx.ConnectError("unavailable synthetic provider"),TimeoutError(),ValueError("OPENROUTER_CLOSED_BASE_INVALID")])
def test_video_config_stays_available_and_hides_offline_provider(video_api,monkeypatch,failure,tmp_path):
    async def down(): raise failure
    async def unwanted_rate_request(): pytest.fail("No quote conversion is needed without a provider catalogue")
    monkeypatch.setattr(main,"fetch_openrouter_video_catalog",down)
    monkeypatch.setattr(main,"fetch_usd_rub_rate",unwanted_rate_request)
    monkeypatch.setattr(main,"LOCAL_LTX_ENABLED",True)
    workflow = tmp_path / "workflow.json"
    workflow.write_text("synthetic healthy local profile", encoding="utf-8")

    class LocalFixture:
        base_url = "http://isolated-fallback-ltx.invalid"

        async def readiness(self, *, strict=False):
            assert strict
            return {"ready": True}

        async def check_workflow_requirements(self, *, profile, workflow_path):
            assert profile.model_id == "local/ltx-2.3-fast-q3" and workflow_path == workflow
            return {"ok": True}

    monkeypatch.setattr(main,"LOCAL_LTX_WORKFLOW_API_PATH",workflow)
    monkeypatch.setattr(main.ltx_video,"ComfyLtxClient",lambda *a, **k: LocalFixture())
    result=video_api.get("/api/video/config")
    assert result.status_code==200
    data=result.json()
    assert data["authenticated"] and data["videoSlots"]==25
    assert data["modes"]["text_to_video"]
    assert {m["provider"] for m in data["modes"]["text_to_video"]}=={"local_ltx"}
    assert data["exchange"]["usdRub"] is None
