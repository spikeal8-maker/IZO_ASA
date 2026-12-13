"""Offline exact-shape and narrow HTTP dispatch tests for the Polza-image relay."""
import importlib.util
import io
import json
from email.message import Message
from pathlib import Path

import pytest

FILE = Path(__file__).resolve().parents[1] / "ops/docker/dev/polza_image_relay.py"
SPEC = importlib.util.spec_from_file_location("polza_image_relay_fixture", FILE)
assert SPEC and SPEC.loader
relay = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(relay)

AUTH = "Bearer pza_fixture123456"
BODY = json.dumps({"model": "bytedance/seedream-4", "input": {"prompt": "blue square", "aspect_ratio": "1:1", "image_resolution": "1K"}, "async": True}).encode()


def simulate(monkeypatch, method, path, *, auth=AUTH, body=BODY, enabled=True, extra=()):
    handler = object.__new__(relay.Handler)
    handler.enabled = enabled
    handler.command, handler.path, handler.request_version = method, path, "HTTP/1.1"
    handler.headers = Message()
    handler.headers["Host"] = relay.LOCAL_HOST
    if auth is not None:
        handler.headers["Authorization"] = auth
    if method == "POST":
        handler.headers["Content-Type"] = "application/json"
        handler.headers["Content-Length"] = str(len(body))
    for k, v in extra:
        handler.headers[k] = v
    handler.rfile = io.BytesIO(body)
    handler.connection = type("Socket", (), {"settimeout": lambda *_: None})()
    calls, replies = [], []
    def forward(*args):
        calls.append(args)
        return 201 if method == "POST" else 200, b"{}"
    monkeypatch.setattr(relay, "forward", forward)
    handler.reply = lambda status, data: replies.append((status,data))
    handler.dispatch()
    return calls, replies


def test_readiness_distinguishes_disabled_submit_from_liveness(monkeypatch):
    for enabled in (False, True):
        calls, reply = simulate(monkeypatch, "GET", "/healthz", auth=None, enabled=enabled)
        assert not calls and reply[0][0] == 200
        calls, reply = simulate(monkeypatch, "GET", "/readyz", auth=None, enabled=enabled)
        assert not calls and reply[0][0] == (204 if enabled else 503)


def test_nano_banana_relay_accepts_only_reviewed_text_image_contract():
    request = {"model": "google/gemini-2.5-flash-image", "input": {"prompt": "blue square", "aspect_ratio": "1:1"}, "async": True}
    relay.validate_body(json.dumps(request).encode())
    for bad in ({"image_resolution": "1K"}, {"images": []}, {"aspect_ratio": "16:9"}):
        with pytest.raises(ValueError):
            relay.validate_body(json.dumps(request | {"input": request["input"] | bad}).encode())
    status = json.dumps({"object": "media.generation", "id": "aig_fixture1", "model": request["model"],
        "status": "completed", "data": {"url": "https://s3.polza.ai/f/123/aig_fixture1.png"}}).encode()
    assert relay.image_target(status, "aig_fixture1") == "/f/123/aig_fixture1.png"


def test_only_canonical_body_post_and_exact_status_get_forward_once(monkeypatch):
    calls, replies = simulate(monkeypatch,"POST",relay.PATH)
    assert calls == [("POST",relay.PATH,AUTH,BODY)] and replies[0][0] == 201
    calls, replies = simulate(monkeypatch,"GET",relay.PATH+"/aig_fixture")
    assert calls == [("GET",relay.PATH+"/aig_fixture",AUTH,None)] and replies[0][0] == 200


@pytest.mark.parametrize("method,path", [
    ("GET","/v1/models"), ("POST","/api/v1/chat/completions"), ("GET","/api/v1/media/aig_id?x=1"),
    ("GET","/api/v1/media/aig_foo%2F"), ("GET","/api/v1/media/../x"), ("POST","/api/v1/media/aig_x"),
])
def test_no_arbitrary_paths(monkeypatch,method,path):
    calls,replies=simulate(monkeypatch,method,path)
    assert calls == [] and replies[0][0] == 403


@pytest.mark.parametrize("options,code", [
    ({"enabled":False},403), ({"auth":None},401), ({"extra":[("Host","evil")]},400),
    ({"extra":[("Cookie","secret")]},400), ({"extra":[("Transfer-Encoding","chunked")]},400),
    ({"extra":[("Authorization",AUTH)]},401), ({"extra":[("Content-Length","1")]},400),
    ({"body":b"x"*(relay.MAX_BODY+1)},413),
])
def test_scope_and_framing_fail_before_dispatch(monkeypatch,options,code):
    calls,replies=simulate(monkeypatch,"POST",relay.PATH,**options)
    assert calls == [] and replies[0][0] == code
    assert b"secret" not in replies[0][1] and AUTH.encode() not in replies[0][1]


@pytest.mark.parametrize("change", [
    {"async":False}, {"async":1}, {"model":"google/veo3"}, {"input":{"prompt":"\u0000"}},
    {"input":{"prompt":"x","images":[{"type":"url","data":"https://other.invalid"}]}},
    {"input":{"prompt":"x","n":10}}, {"input":{"prompt":" "}}, {"provider":{}},
    {"input":{"prompt":"x","aspect_ratio":"1:1","image_resolution":"2K"}},
    {"input":{"prompt":"x","aspect_ratio":"9:16","image_resolution":"1K"}},
])
def test_body_rejects_all_extra_modes_parameters(monkeypatch,change):
    body=json.loads(BODY)|change
    calls,replies=simulate(monkeypatch,"POST",relay.PATH,body=json.dumps(body).encode())
    assert calls == [] and replies[0][0] == 400


@pytest.mark.parametrize("scenario,status", [("chunked",201),("oversize",502),("timeout",504),("redirect",502)])
def test_forward_reads_decoded_bounded_stream_and_never_redirects_or_retries(monkeypatch,scenario,status):
    calls=[]
    class Socket:
        def settimeout(self,_): pass
        def close(self): pass
    class Reply:
        status = 307 if scenario=="redirect" else 201
        length = None
        def __init__(self):
            self.data=io.BytesIO(b"x"*(relay.MAX_RESPONSE+1) if scenario=="oversize" else b'{"ok":true}')
        def getheader(self,name,default=None): return "application/json" if name=="Content-Type" else default
        def read1(self,n): return self.data.read(n)
        def close(self): pass
    class Conn:
        def __init__(self,host,port,**kw):
            assert host=="polza.ai" and port==443
            self.sock=Socket()
        def request(self,method,path,**kw):
            calls.append((method,path,kw))
        def getresponse(self):
            if scenario=="timeout": raise TimeoutError("secret upstream text")
            return Reply()
        def close(self): pass
    monkeypatch.setattr(relay.http.client,"HTTPSConnection",Conn)
    code,data=relay.forward("POST",relay.PATH,AUTH,BODY)
    assert code==status and len(calls)==1
    assert AUTH.encode() not in data and b"secret" not in data



def status_payload(url, *, state="completed", sid="aig_fixture"):
    return json.dumps({"object": "media.generation", "id": sid, "model": relay.MODEL,
                       "status": state, "data": {"url": url}}).encode()


@pytest.mark.parametrize("url,state,sid,valid", [
    ("https://s3.polza.ai/f/image.png?fixture=1", "completed", "aig_fixture", True),
    ("https://s3.polza.ai/f/image.png", "processing", "aig_fixture", False),
    ("https://s3.polza.ai/f/image.png", "completed", "aig_wrong", False),
    ("http://s3.polza.ai/f/image.png", "completed", "aig_fixture", False),
    ("https://s3.polza.ai.other.invalid/f/image.png", "completed", "aig_fixture", False),
    ("https://s3.polza.ai/f/../private.png", "completed", "aig_fixture", False),
    ("https://s3.polza.ai/f/%2e%2e/private.png", "completed", "aig_fixture", False),
])
def test_cdn_target_requires_matching_completed_status(url, state, sid, valid):
    payload = status_payload(url, state=state, sid=sid)
    if valid:
        assert relay.image_target(payload, "aig_fixture") == "/f/image.png?fixture=1"
    else:
        with pytest.raises(ValueError):
            relay.image_target(payload, "aig_fixture")


@pytest.mark.parametrize("code,mime,size,expect", [
    (200, "image/png", 3, 200),
    (302, "image/png", 3, 502),
    (200, "text/html", 3, 502),
    (200, "image/png", relay.MAX_IMAGE + 1, 502),
])
def test_image_read_is_bounded_never_redirects_or_sends_bearer_to_cdn(monkeypatch, code, mime, size, expect):
    calls = []

    def forward(*args):
        calls.append(("status", args))
        return 200, status_payload("https://s3.polza.ai/f/image.png")

    class Conn:
        status = code
        length = size

        def __init__(self, host, port, **_):
            assert host == "s3.polza.ai" and port == 443
            self.sock = self

        def request(self, method, path, *, headers):
            calls.append(("download", method, path))
            assert not any(key.casefold() == "authorization" for key in headers)
            assert all(AUTH not in value for value in headers.values())

        def settimeout(self, _): pass
        def getresponse(self): return self
        def getheader(self, name, default=""): return mime if name == "Content-Type" else default
        def read1(self, maximum): return b"PNG"[:maximum]
        def close(self): pass

    monkeypatch.setattr(relay, "forward", forward)
    monkeypatch.setattr(relay.http.client, "HTTPSConnection", Conn)
    status, data, kind = relay.get_image("aig_fixture", AUTH)
    assert status == expect and len(calls) == 2
    assert calls[0] == ("status", ("GET", relay.PATH + "/aig_fixture", AUTH, None))
    assert calls[1] == ("download", "GET", "/f/image.png")
    assert AUTH.encode() not in data
    assert kind == ("image/png" if status == 200 else "application/json")


def test_real_shape_array_and_numeric_generation_id_for_artifact():
    sid = "gen_9876543210123456789"
    assert relay.allowed_path("GET", relay.PATH + "/" + sid)
    assert relay.artifact_id("GET", relay.ARTIFACT + sid) == sid
    assert not relay.allowed_path("GET", relay.PATH + "/gen_" + "x" * 19)
    raw = json.dumps({"object": "media.generation", "id": sid, "model": relay.MODEL, "status": "completed",
                      "data": [{"url":"https://s3.polza.ai/f/synthetic.jpg"}], "usage":{"cost_rub":3}}).encode()
    assert relay.image_target(raw, sid) == "/f/synthetic.jpg"
    bad = json.loads(raw)
    bad["data"].append(bad["data"][0])
    with pytest.raises(ValueError,match="unverified image record"):
        relay.image_target(json.dumps(bad).encode(), sid)
