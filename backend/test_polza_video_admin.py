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

def test_inline_first_media_publication_uses_exact_quote_and_project_credit(tmp_path):
    from app.services.polza_image_quote import MODEL_ID as IMAGE
    from app.services.polza_catalog import CATALOG_SETTINGS_KEY
    import json

    def db():
        return sqlite3.connect(tmp_path / "inline-media.sqlite")
    stamp = datetime.now(timezone.utc).isoformat()
    rows = [
        {"id": IMAGE, "provider": "polza", "modelType": "image", "upstreamId": "bytedance/seedream-4",
         "currency": "RUB", "pricingConditional": False, "quotedUnits": [{"unit":"per_request", "amount":"3.00"}]},
        {"id": MODEL, "modelType": "video", OBSERVED_FIELD: {"provider":"mie", "seconds":1,
         "resolution":"480p", "aspect":"16:9", "clipRub":"1.62", "maxKnownClipRub":"3.0375"}},
    ]
    with closing(db()) as c, c:
        c.execute("CREATE TABLE admin_settings(key TEXT PRIMARY KEY,value_json TEXT,updated_at TEXT)")
    def save_quotes(revision):
        with closing(db()) as c, c:
            c.execute("INSERT OR REPLACE INTO admin_settings VALUES (?,?,?)", (CATALOG_SETTINGS_KEY, json.dumps(
                {"revision":revision, "fetchedAt":stamp, "lastError":None, "rows":rows}), stamp))
    save_quotes(1)
    def admin(request: Request):
        if request.headers.get("x-test-role") != "admin":
            raise HTTPException(403)
        return {"internal_user_id":"owner"}
    entries = []
    app = FastAPI()
    app.include_router(create_polza_admin_router(SimpleNamespace(
        require_admin=admin, db=db, record_audit=lambda *a, **k: entries.append(a[1]),
        openrouter_economy_settings=lambda: {"tokenRub":2.5})))
    with TestClient(app, headers={"x-test-role":"admin"}) as client:
        for route, retail, cap, code in [("image","5","3","POLZA_IMAGE_CONFIG_STALE"), ("video","5.07","3.0375","VIDEO_POLICY_STALE")]:
            endpoint = f"/polza/{route}-policy"
            rev = client.get(endpoint).json()["revision"]
            draft = {"enabled":True,"plans":["pro"],"retailRub":retail}
            under = client.put(endpoint, json={"revision":rev,"policy":draft | {"retailRub":"2","previewQuoteRub":cap}})
            assert under.status_code == 422
            assert client.get(endpoint).json()["revision"] == rev
            baseline_policy = client.get(endpoint).json()["policy"]
            audit_count = len(entries)
            new_cap, new_retail = ("3.3", "5.5") if route == "image" else ("3.12", "5.2")
            if route == "image":
                rows[0]["quotedUnits"][0]["amount"] = new_cap
            else:
                rows[1][OBSERVED_FIELD]["maxKnownClipRub"] = new_cap
            save_quotes(8 if route == "image" else 10)
            still = client.get(endpoint).json()
            assert still["revision"] == rev
            for candidate in (draft, draft | {"previewQuoteRub":123}, draft | {"previewQuoteRub":cap}):
                refused = client.put(endpoint, json={"revision":rev,"policy":candidate})
                assert refused.status_code == 409 and refused.json()["detail"] == "POLZA_MEDIA_SUPPLIER_PRICE_CHANGED"
                assert client.get(endpoint).json()["policy"] == baseline_policy and len(entries) == audit_count
            cap, retail = new_cap, new_retail
            draft = draft | {"retailRub":retail}
            first = client.put(endpoint, json={"revision":rev,"policy":draft | {"previewQuoteRub":cap}})
            assert first.status_code == 200 and first.json()["policy"] == draft | {"creditRub":"2.5","supplierCapRub":cap}
            stale = client.put(endpoint, json={"revision":rev,"policy":draft})
            assert stale.status_code == 409 and stale.json()["detail"] == code
            saved = first.json()
            access = client.put(endpoint, json={"revision":saved["revision"],"policy":draft | {"plans":["plus"]}})
            assert access.status_code == 200 and access.json()["policy"] == saved["policy"] | {"plans":["plus"]}
            saved = access.json()
            bumped = "4" if route == "image" else "3.25"
            if route == "image":
                rows[0]["quotedUnits"][0]["amount"] = bumped
            else:
                rows[1][OBSERVED_FIELD]["maxKnownClipRub"] = bumped
            save_quotes(9 if route == "image" else 11)
            current = draft | {"plans":["plus"]}
            blocked = client.put(endpoint, json={"revision":saved["revision"],"policy":current | {"plans":["pro"]}})
            assert blocked.status_code == 422
            stale_quote = client.put(endpoint, json={"revision":saved["revision"],
                "policy":current | {"retailRub":"7","repriceSupplierRub":cap}})
            assert stale_quote.status_code == 409 and stale_quote.json()["detail"] == "POLZA_MEDIA_SUPPLIER_PRICE_CHANGED"
            combined = client.put(endpoint, json={"revision":saved["revision"],
                "policy":current | {"plans":["pro"],"retailRub":"7","repriceSupplierRub":bumped}})
            assert combined.status_code == 422 and combined.json()["detail"] == "POLZA_MEDIA_REPRICE_SEPARATE"
            assert client.get(endpoint).json()["policy"] == saved["policy"]
            updated = client.put(endpoint, json={"revision":saved["revision"],
                "policy":current | {"retailRub":"7","repriceSupplierRub":bumped}})
            assert updated.status_code == 200
            assert updated.json()["policy"] == saved["policy"] | {"retailRub":"7","supplierCapRub":bumped}
            off = client.put(endpoint, json={"revision":updated.json()["revision"],
                "policy":current | {"enabled":False,"retailRub":"7"}})
            assert off.status_code == 200 and off.json()["policy"] == updated.json()["policy"] | {"enabled":False}
    assert len(entries) == 8
