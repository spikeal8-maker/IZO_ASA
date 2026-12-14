from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace

import pytest

from ops.docker.dev import polza_nano25_dedicated_relay as sidecar
from ops.docker.dev import polza_nano25_tls as tls

_AUTH = "Bearer pza_" + "fixture-only-key"
_ID = "aig_nano_fixture"
_NOW = datetime.now(timezone.utc)
_JOB = "job_20261214_171800_31415926"
_PNG = b"\x89PNG\r\n\x1a\nfixture bytes, decode belongs to the IZO artifact worker"
_BODY = json.dumps({
    "model": sidecar.policy.MODEL, "input": {"prompt":"Green square","aspect_ratio":"1:1"}, "async": True,
    "provider": {"only":["mie"],"allow_fallbacks":False,"require_parameters":True,
                 "max_price":{"image":2.90,"request":2.90}},
}).encode("ascii")


def _approval(*, expires=None):
    return sidecar.Approval(_JOB,Decimal("2.90"),sha256(b"Green square").hexdigest(),
                            sha256(_AUTH.encode()).hexdigest(), expires or _NOW+timedelta(minutes=4))


def _media(state, *, cost="2.45", units=1, url="https://s3.polza.ai/f/signed.png?token=fixture"):
    value = {"object":"media.generation","model":sidecar.policy.MODEL,"id":_ID,"status":state}
    if state == "completed":
        value.update(data=[{"url":url}], usage={"cost_rub":cost,"output_units":units})
    return tls.Wire(200,"application/json",json.dumps(value).encode("ascii"))


def _state(path):
    with sqlite3.connect(path) as c:
        return c.execute("SELECT state,supplier_id FROM attempt").fetchall()


def test_native_receipt_exact_known_id_and_no_asset_bearer(tmp_path):
    db = tmp_path / "attempt.sqlite3"
    calls = []

    def supplier(**req):
        calls.append(req)
        if req["method"] == "POST":
            assert _state(db) == [("dispatching",None)]
            assert req["body"] == _BODY and req["expires"] == _approval().expires
            return _media("pending")
        if req["method"] == "GET":
            return _media("completed")
        assert req == {"method":"ASSET","target":"/f/signed.png?token=fixture"}
        return tls.Wire(200,"image/png",_PNG)

    relay = sidecar.AttemptRelay(_approval(),db,upstream=supplier,clock=lambda:_NOW)
    assert relay.ready()
    for bad in (_BODY.replace(b"Green", b"Black"),_BODY.replace(b"mie",b"any"),
                _BODY.replace(b"2.9",b"3.0"), _BODY.replace(b"false",b"true")):
        with pytest.raises(ValueError):
            relay.submit(_AUTH,bad)
    with pytest.raises(ValueError):
        relay.submit("Bearer pza_otherkey",_BODY)
    with pytest.raises(ValueError):
        relay.status(_AUTH,_ID)
    assert not calls and not _state(db)
    assert relay.submit(_AUTH,_BODY).status == 201
    assert _state(db) == [("acknowledged",_ID)]
    # Restart uses the existing known ID, not an in-memory flag.
    relay = sidecar.AttemptRelay(_approval(),db,upstream=supplier,clock=lambda:_NOW+timedelta(hours=1))
    assert relay.ready()
    for wrong_auth, wrong_id in (("Bearer pza_otherkey",_ID),(_AUTH,"aig_unreachable")):
        with pytest.raises(ValueError):
            relay.status(wrong_auth,wrong_id,artifact=True)
    with pytest.raises(ValueError):
        relay.submit(_AUTH,_BODY)
    status = json.loads(relay.status(_AUTH,_ID).body)
    assert status["usage"] == {"cost_rub":"2.45","output_units":1}
    assert status["data"] == [{"url":"https://s3.polza.ai/f/signed.png"}]
    assert relay.status(_AUTH,_ID,artifact=True).body == _PNG
    assert [req["method"] for req in calls] == ["POST","GET","GET","ASSET"]
    assert _AUTH.encode() not in db.read_bytes()


@pytest.mark.parametrize("cost,units,url", [
    ("3.00",1,"https://s3.polza.ai/f/a"), (None,1,"https://s3.polza.ai/f/a"),
    ("2.45",2,"https://s3.polza.ai/f/a"), ("2.45",True,"https://s3.polza.ai/f/a"),
    ("2.45",1,"https://other.invalid/f/a"), ("2.45",1,"https://s3.polza.ai/f/../a"),
])
def test_bad_native_receipt_or_cdn_address_never_opens_asset(tmp_path,cost,units,url):
    def supplier(**req):
        assert req["method"] in {"POST","GET"}
        return _media("pending") if req["method"] == "POST" else _media("completed",cost=cost,units=units,url=url)
    relay = sidecar.AttemptRelay(_approval(),tmp_path/"db",upstream=supplier,clock=lambda:_NOW)
    relay.submit(_AUTH,_BODY)
    with pytest.raises(ValueError):
        relay.status(_AUTH,_ID,artifact=True)


def test_concurrent_claim_timeout_restart_and_expiry(tmp_path):
    now = [_NOW]
    calls = []
    path = tmp_path/"once.sqlite3"

    def loss(**req):
        calls.append(req)
        raise TimeoutError("synthetic loss")

    relay = sidecar.AttemptRelay(_approval(),path,upstream=loss,clock=lambda:now[0])
    def run(_):
        with pytest.raises(sidecar._Reject) as exc:
            relay.submit(_AUTH,_BODY)
        return exc.value.status

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(run,range(2))) == [409,502]
    assert _state(path) == [("unknown",None)] and len(calls) == 1
    restarted = sidecar.AttemptRelay(_approval(),path,upstream=lambda **_:pytest.fail("no repeat"),clock=lambda:now[0])
    with pytest.raises(sidecar._Reject,match="409"):
        restarted.submit(_AUTH,_BODY)
    with pytest.raises(sidecar._Reject,match="404"):
        restarted.status(_AUTH,_ID)
    expired = sidecar.AttemptRelay(_approval(expires=_NOW-timedelta(seconds=1)),tmp_path/"expired.sqlite3",
                                    upstream=lambda **_:pytest.fail("no expired send"),clock=lambda:now[0])
    assert not expired.ready()
    with pytest.raises(sidecar._Reject,match="403"):
        expired.submit(_AUTH,_BODY)


def test_tls_fixed_hosts_timeout_no_redirect_and_no_artifact_bearer(monkeypatch):
    created, requested = [], []
    current = [100.0]
    monkeypatch.setattr(tls, "time", SimpleNamespace(monotonic=lambda:current[0]))

    class TLSFixture:
        def __init__(self, host, port, *, timeout, context):
            created.append((host,port,timeout,context))
            self.sock = SimpleNamespace(settimeout=lambda _:None,close=lambda:None)
            self.host = host

        def connect(self):
            if current[0] == 200:
                current[0] += 100

        def request(self, method, target, *, body, headers):
            requested.append((self.host,method,target,headers))

        def getresponse(self):
            if self.host == tls.MEDIA_HOST:
                return SimpleNamespace(status=307,close=lambda:None)
            return SimpleNamespace(status=200,length=len(_PNG),close=lambda:None,
                                   getheader=lambda k,d: "image/png" if k == "Content-Type" else d,
                                   read1=lambda n:_PNG[:n])

        def close(self):
            pass

    monkeypatch.setattr(tls.http.client,"HTTPSConnection",TLSFixture)
    expires = datetime.now(timezone.utc)+timedelta(seconds=10)
    assert tls.exchange(method="POST",target=tls.MEDIA_PATH,authorization=_AUTH,body=_BODY,expires=expires).status == 307
    assert tls.exchange(method="ASSET",target="/f/fixed.png").body == _PNG
    with pytest.raises(ValueError):
        tls.exchange(method="ASSET",target="/f/fixed.png",authorization=_AUTH)
    current[0] = 200
    with pytest.raises(TimeoutError):
        tls.exchange(method="POST",target=tls.MEDIA_PATH,authorization=_AUTH,body=_BODY,expires=expires)
    assert [row[:3] for row in created] == [(tls.MEDIA_HOST,443,5.0),(tls.ASSET_HOST,443,5.0),(tls.MEDIA_HOST,443,5.0)]
    assert requested[0][3]["Authorization"] == _AUTH and "Authorization" not in requested[1][3]
    assert len(requested) == 2
    assert all(ctx.check_hostname and ctx.verify_mode == tls.ssl.CERT_REQUIRED for _,_,_,ctx in created)


@pytest.mark.skipif(os.name != "posix",reason="real Unix stream server")
def test_real_unix_uses_exact_dedicated_host_and_sanitized_http(tmp_path):
    db = tmp_path/"durable.sqlite3"
    calls = []
    def vendor(**req):
        calls.append(req)
        if req["method"] == "POST":
            return _media("pending")
        if req["method"] == "GET":
            return _media("completed")
        return tls.Wire(200,"image/png",_PNG)

    class Client(HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
            self.sock.settimeout(self.timeout)
            self.sock.connect(self.path)

    def endpoint(method, target, *, body=None, headers=None):
        c = Client(sidecar.policy.HOST,timeout=4)
        c.path = address
        try:
            c.request(method,target,body=body,headers=headers or {})
            r = c.getresponse()
            assert r.getheader("Cache-Control") == "no-store"
            return r.status,r.read()
        finally:
            c.close()

    with TemporaryDirectory(prefix="zn25-") as folder:
        address = str(Path(folder)/"relay.sock")
        with sidecar.UnixServer(address,sidecar.Handler) as server:
            server.nano25 = sidecar.AttemptRelay(_approval(),db,upstream=vendor,clock=lambda:_NOW)
            thread = Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                assert endpoint("GET","/readyz")[0] == 204
                assert endpoint("GET","/readyz",headers={"Host":"polza-image-relay.invalid"})[0] == 400
                assert endpoint("POST",tls.MEDIA_PATH,body=_BODY)[0] == 401
                auth = {"Authorization":_AUTH}
                json_headers = auth | {"Content-Type":"application/json"}
                assert endpoint("POST",tls.MEDIA_PATH,body=_BODY,headers=json_headers)[0] == 201
                assert endpoint("POST",tls.MEDIA_PATH,body=_BODY,headers=json_headers)[0] == 409
                assert endpoint("GET",tls.MEDIA_PATH+"/"+_ID+"?x=1",headers=auth)[0] == 403
                assert endpoint("GET","/artifact/"+_ID,headers=auth) == (200,_PNG)
            finally:
                server.shutdown()
                thread.join(timeout=4)
    assert [req["method"] for req in calls] == ["POST","GET","ASSET"]


def test_crash_leaves_durable_dispatching_and_conflicting_native_alias_stays_private(tmp_path):
    db = tmp_path/"interrupted.sqlite"

    def crash(**_):
        raise SystemExit("synthetic interruption before ack")

    relay = sidecar.AttemptRelay(_approval(),db,upstream=crash,clock=lambda:_NOW)
    with pytest.raises(SystemExit):
        relay.submit(_AUTH,_BODY)
    assert _state(db) == [("dispatching",None)]
    relay = sidecar.AttemptRelay(_approval(),db,upstream=lambda **_:pytest.fail("no re-send"),clock=lambda:_NOW)
    with pytest.raises(sidecar._Reject,match="409"):
        relay.submit(_AUTH,_BODY)

    def conflicting(**req):
        assert req["method"] in {"POST","GET"}
        if req["method"] == "POST":
            return _media("pending")
        raw = json.loads(_media("completed").body)
        raw["usage"]["cost"] = "3.00"
        return tls.Wire(200,"application/json",json.dumps(raw).encode("ascii"))

    relay = sidecar.AttemptRelay(_approval(),tmp_path/"conflict.sqlite",upstream=conflicting,clock=lambda:_NOW)
    relay.submit(_AUTH,_BODY)
    with pytest.raises(ValueError,match="conflicting native cost"):
        relay.status(_AUTH,_ID,artifact=True)
    with pytest.raises(ValueError,match="too far"):
        sidecar.AttemptRelay(_approval(expires=_NOW+timedelta(minutes=6)),tmp_path/"future",clock=lambda:_NOW)
