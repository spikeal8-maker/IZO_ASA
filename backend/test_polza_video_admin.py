from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
import sqlite3

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from app.api.routers.polza_admin import create_polza_admin_router
from app.services.polza_catalog import save_refreshed
from app.services.polza_image_policy_admin import read_policy as image_policy
from app.services.polza_video_sale import MODEL, OBSERVED_FIELD, local_sale


def test_admin_video_policy_is_audited_restartable_and_separate_from_images(tmp_path):
    p=tmp_path/"polza-admin.sqlite"
    def db(): return sqlite3.connect(p)
    stamp=datetime.now(timezone.utc).isoformat()
    with closing(db()) as c,c:
        c.execute("CREATE TABLE admin_settings(key TEXT PRIMARY KEY,value_json TEXT,updated_at TEXT)")
        c.execute("CREATE TABLE audit_fixture(action TEXT)")
        save_refreshed(c,[{"id":MODEL,"modelType":"video",OBSERVED_FIELD:{"provider":"mie","seconds":1,"resolution":"480p",
            "aspect":"16:9","clipRub":"1.62","maxKnownClipRub":"3.0375"}}],now=stamp)
    def admin(request: Request):
        if request.headers.get("x-test-role")!="admin":
            raise HTTPException(403,"not admin")
        return {"internal_user_id":"owner"}
    def audit(conn, action, **_):
        conn.execute("INSERT INTO audit_fixture VALUES (?)",(action,))
    app=FastAPI()
    app.include_router(create_polza_admin_router(SimpleNamespace(require_admin=admin,db=db,record_audit=audit)))
    endpoint="/polza/video-policy"
    headers={"x-test-role":"admin"}
    with TestClient(app) as client:
        assert client.get(endpoint).status_code==403
        before=client.get(endpoint,headers=headers).json()
        assert before["supplierRub"]=="1.62" and before["maximumKnownRub"]=="3.0375" and before["policy"]["enabled"] is False
        policy={"enabled":True,"plans":["plus"],"retailRub":"5","creditRub":"0.4","supplierCapRub":"3.5"}
        denied=client.put(endpoint,json={"revision":before["revision"],"policy":policy},headers=headers|{"x-test-role":"guest"})
        assert denied.status_code==403
        bad=client.put(endpoint,json={"revision":before["revision"],"policy":policy|{"supplierCapRub":"2"}},headers=headers)
        assert bad.status_code==422
        accepted=client.put(endpoint,json={"revision":before["revision"],"policy":policy},headers=headers)
        assert accepted.status_code==200 and accepted.json()["policy"]==policy
        stale=client.put(endpoint,json={"revision":before["revision"],"policy":policy},headers=headers)
        assert stale.status_code==409
    with closing(db()) as c:
        assert c.execute("SELECT action FROM audit_fixture").fetchall()==[("admin_polza_video_policy_saved",)]
        assert not image_policy(c)["policy"]["enabled"]
        assert local_sale(c,"plus",runtime_allow=False) is None
        admin_only=local_sale(c,"plus",runtime_allow=True)
        assert admin_only.retail_rub==Decimal(5) and admin_only.credits==13
