"""Admin video operational labels are independent of stored policy."""
from contextlib import closing
from datetime import datetime, timezone
from types import SimpleNamespace
import sqlite3

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from app.api.routers.polza_admin import create_polza_admin_router
from app.services import polza_video_runtime as rt
from app.services.polza_catalog import save_refreshed
from app.services.polza_video_sale import MODEL, OBSERVED_FIELD

ENDPOINT = "/polza/video-policy"


def test_video_gate_only_reports_safe_status_and_keeps_policy(tmp_path, monkeypatch):
    def db():
        return sqlite3.connect(tmp_path/"admin-video.sqlite")
    mark={"provider":"mie","seconds":1,"resolution":"480p","aspect":"16:9","clipRub":"1.62","maxKnownClipRub":"3.0375"}
    def refresh():
        with closing(db()) as conn, conn:
            save_refreshed(conn,[{"id":MODEL,"modelType":"video",OBSERVED_FIELD:mark}],
                           now=datetime.now(timezone.utc).isoformat())
    with closing(db()) as conn, conn:
        conn.execute("CREATE TABLE admin_settings(key TEXT PRIMARY KEY,value_json TEXT,updated_at TEXT)")
    refresh()
    def auth(req: Request):
        if req.headers.get("x-role") != "admin":
            raise HTTPException(403,"ADMIN_REQUIRED")
        return {"internal_user_id":"fixture"}
    def forbidden(*args, **kwargs):
        raise AssertionError("policy status must not read secrets or probe")
    app=FastAPI()
    deps=SimpleNamespace(require_admin=auth,db=db,record_audit=lambda *_a,**_k:None,secret_get=forbidden)
    app.include_router(create_polza_admin_router(deps,probe=forbidden))
    monkeypatch.delenv(rt.ENABLE,raising=False); monkeypatch.delenv(rt.SALES,raising=False)
    monkeypatch.delenv(rt.ENV,raising=False)
    monkeypatch.setattr(rt,"_socket_ready",lambda:False)
    monkeypatch.setattr(rt,"_ready_until",0.0)
    with TestClient(app,headers={"x-role":"admin"}) as c:
        assert c.get(ENDPOINT,headers={"x-role":"user"}).status_code==403
        assert c.put(ENDPOINT,headers={"x-role":"user"},json={}).status_code==403
        def state(): return c.get(ENDPOINT).json()
        first=state()
        assert first["runtimeState"]=="worker_disabled" and first["supplierRub"]=="1.62"
        assert set(first)=={"revision","policy","model","supplierRub","maximumKnownRub","pricingObservedAt","runtimeState"}
        policy={"enabled":True,"plans":["plus"],"retailRub":"5","creditRub":"0.4","supplierCapRub":"3.5"}
        saved=c.put(ENDPOINT,json={"revision":first["revision"],"policy":policy}).json()
        assert saved["policy"]==policy and saved["runtimeState"]=="worker_disabled"
        monkeypatch.setenv(rt.ENABLE,"1"); monkeypatch.setenv(rt.ENV,rt.SOCKET)
        assert state()["runtimeState"]=="sales_disabled"
        monkeypatch.setenv(rt.SALES,"1")
        assert state()["runtimeState"]=="relay_not_ready"
        monkeypatch.setattr(rt,"_ready_until",rt.monotonic()+30)
        assert state()["runtimeState"]=="relay_not_ready"
        monkeypatch.setattr(rt,"_socket_ready",lambda:True)
        mark["maxKnownClipRub"]="3.12"; refresh()
        result=state()
        assert result["runtimeState"]=="ready" and result["maximumKnownRub"]=="3.12"
        assert result["revision"]==saved["revision"] and result["policy"]==policy
