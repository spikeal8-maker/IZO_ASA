from asyncio import sleep, run
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal

import main
from app.services.polza_catalog import save_refreshed
from app.services.polza_video_runtime import SALES, ENABLE
from app.services.polza_video_sale import MODEL, OBSERVED_FIELD, read_policy, write_policy
from app.integrations import polza_video_uds


def test_closed_by_default_live_offer_requires_every_real_gate(monkeypatch):
    item=main._pvr
    main.init_db()
    stamp=datetime.now(timezone.utc).isoformat()
    with closing(main.db()) as c,c:
        c.execute("INSERT INTO users (id,language,role,plan,token_balance,created_at,last_login_at) VALUES (?,?,?,?,?,?,?)",
                  ("worker-owner","ru","user","business",100,stamp,stamp))
        save_refreshed(c,[{"id":MODEL,"modelType":"video",OBSERVED_FIELD:{"provider":"mie","seconds":1,"resolution":"480p",
            "aspect":"16:9","clipRub":"1.62","maxKnownClipRub":"3.0375"}}],now=stamp)
        rev,_=read_policy(c)
        write_policy(c,rev,{"enabled":True,"plans":["business"],"retailRub":"5","creditRub":"0.4","supplierCapRub":"3.5"},
                     now_iso=stamp,audit=lambda _:None)

    def offer(owner="worker-owner"):
        with closing(main.db()) as c: return item.resolve_sale(c,owner)

    assert offer() is None
    monkeypatch.setenv(ENABLE,"1")
    monkeypatch.setenv(SALES,"1")
    monkeypatch.setenv(polza_video_uds.ENV,polza_video_uds.SOCKET)
    monkeypatch.setattr(item,"_socket_ready",lambda:True)
    assert offer() is None

    class HealthFixture:
        def __init__(self,key): assert key=="fixture-only"
        async def ready(self): return True
    monkeypatch.setattr(item,"PrivateVideoMedia",HealthFixture)
    async def verify():
        assert not item.POLZA_VIDEO_CONSUMER.running
        item.POLZA_VIDEO_CONSUMER.start(lambda:item.run(main.db,lambda _:"fixture-only",main.MEDIA,lambda *_:None,allow_job=lambda *_:False))
        for _ in range(50):
            current=offer()
            if current is not None: break
            await sleep(.03)
        try:
            assert current is not None and current.retail_rub==Decimal(5) and current.credits==13
            assert offer("other-owner") is None
            monkeypatch.setattr(item,"_socket_ready",lambda:False)
            assert offer() is None
            monkeypatch.setattr(item,"_socket_ready",lambda:True)
            monkeypatch.setenv(SALES,"0")
            assert offer() is None
        finally:
            await item.POLZA_VIDEO_CONSUMER.stop()
        monkeypatch.setenv(SALES,"1")
        assert offer() is None
    run(verify())
