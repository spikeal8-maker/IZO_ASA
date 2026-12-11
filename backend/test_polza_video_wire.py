import asyncio
from decimal import Decimal
import json

import httpx
import imageio_ffmpeg
import pytest
import subprocess

from app.integrations import polza_video_wire as wire
from app.services.polza_video_offer import ExactVideoQuote

SID = "aig_fixture_video"
VIDEO = "https://s3.polza.ai/f/123/2026/12/aig_fixture_video.mp4"
PRICE = ExactVideoQuote(Decimal("1.62"),Decimal("3.0375"),"f"*64)


def payload(state="pending",**extra):
    return {"object":"media.generation","id":SID,"model":"grok-imagine-video-1-5","status":state,**extra}


def completed(url=VIDEO, cost="1.62"):
    return payload("completed",data={"url":url},usage={"cost_rub":cost})


def validate(p, **kwargs):
    return wire.parse_status(json.dumps(p).encode(),**kwargs)


def test_one_explicit_submit_and_status_only_without_credentials():
    requests = []
    def handler(req):
        requests.append(req)
        assert req.headers.get("authorization") is None
        if req.method == "POST":
            body = json.loads(req.content)
            assert body["provider"] == {"only":["mie"],"allow_fallbacks":False,"max_price":{"request":3.5}}
            assert body["input"] == {"prompt":"ocean","resolution":"480p","aspect_ratio":"16:9","duration":1}
            return httpx.Response(202,json=payload())
        return httpx.Response(200,json=completed())
    client=wire.MockVideoMedia(httpx.MockTransport(handler))
    first=asyncio.run(client.submit("ocean"))
    receipt=asyncio.run(client.poll(first.id))
    assert receipt.cost_rub==PRICE.clip_rub
    assert receipt.artifact_url==VIDEO
    assert [r.method for r in requests]==["POST","GET"]
    assert [str(r.url) for r in requests]==["https://polza.ai/api/v1/media","https://polza.ai/api/v1/media/"+SID]


@pytest.mark.parametrize("reply", ["redirect","timeout","oversize","bad_ack"])
def test_failed_or_ambiguous_submit_is_exactly_one_post(reply):
    calls=[]
    def handler(req):
        calls.append(req.method)
        if reply=="timeout": raise httpx.ReadTimeout("Lost ACK",request=req)
        if reply=="redirect": return httpx.Response(307,headers={"Location":"https://untrusted.invalid"})
        if reply=="oversize": return httpx.Response(200,json=payload(noise="a"*(128*1024)))
        return httpx.Response(200,json={"error":"no vendor ID"})
    c=wire.MockVideoMedia(httpx.MockTransport(handler))
    with pytest.raises(wire.MediaContractError,match="VIDEO_SUBMIT_OUTCOME_UNKNOWN"):
        asyncio.run(c.submit("ocean"))
    assert calls==["POST"]


def test_bad_expected_id_and_status():
    with pytest.raises(wire.MediaContractError,match="MISMATCH"):
        validate(completed(), expected_id="aig_other")
    with pytest.raises(wire.MediaContractError,match="BAD_STATUS"):
        validate(dict(completed(),model="other"))
    with pytest.raises(wire.MediaContractError,match="RECEIPT"):
        validate(payload("completed",data={"url":VIDEO},usage={"cost":1.62}))


@pytest.mark.parametrize("url",[
    "https://s3.polza.ai.attacker.invalid/f/1/a.mp4","https://s3.polza.ai@other.invalid/f/1/a.mp4",
    "https://s3.polza.ai/f/%2e%2e/a.mp4","https://s3.polza.ai/f/1/a.mov","http://s3.polza.ai/f/1/a.mp4",
])
def test_bad_artifact_host_or_shape(url):
    with pytest.raises(wire.MediaContractError,match="BAD_ARTIFACT"):
        validate(completed(url=url))


@pytest.mark.parametrize("cost", [None,"0","NaN","-1",True,"1.000000001"])
def test_missing_or_invalid_native_rub_is_not_a_free_clip(cost):
    with pytest.raises(wire.MediaContractError,match="NATIVE_RECEIPT"):
        validate(completed(cost=cost))


def test_receipt_over_paid_quote_makes_no_cdn_call(tmp_path):
    called=[]
    c=wire.MockVideoMedia(httpx.MockTransport(lambda req: called.append(req)))
    with pytest.raises(wire.MediaContractError,match="RECEIPT_REVIEW"):
        asyncio.run(c.store(validate(completed(cost="3.0375")),PRICE,tmp_path/"clip.mp4"))
    assert called==[] and not (tmp_path/"clip.mp4").exists()


@pytest.mark.parametrize("kind",["redirect","too_large","not_video"])
def test_download_fail_closed_and_no_partial_files(tmp_path,kind):
    target_dir=tmp_path/"video-output"
    target_dir.mkdir()
    calls=[]
    def handler(req):
        calls.append(req)
        if kind=="redirect":
            return httpx.Response(302,headers={"Location":"https://untrusted.invalid"})
        if kind=="too_large":
            return httpx.Response(200,headers={"content-type":"video/mp4","content-length":str(wire.MAX_MP4_BYTES+1)},content=b"small")
        return httpx.Response(200,headers={"content-type":"video/mp4"},content=b"not a video ftyp"+b" "*100)
    c=wire.MockVideoMedia(httpx.MockTransport(handler))
    with pytest.raises(ValueError):
        asyncio.run(c.store(validate(completed()),PRICE,target_dir/"clip.mp4"))
    assert len(calls)==1 and not list(target_dir.iterdir())


def test_real_local_mp4_artifact_atomic_save_and_no_overwrite(tmp_path):
    target_dir=tmp_path/"video-output"
    target_dir.mkdir()
    source=target_dir/"fixture.mp4"
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(),"-nostdin","-hide_banner","-loglevel","error",
                    "-f","lavfi","-i","color=c=blue:s=64x64:d=1:r=8","-an","-c:v","libx264",
                    "-pix_fmt","yuv420p","-movflags","+faststart",str(source)],check=True,timeout=12)
    bytes_=source.read_bytes()
    got=[]
    def handler(req):
        got.append(req)
        assert req.method=="GET" and str(req.url)==VIDEO
        assert req.headers.get("authorization") is None
        return httpx.Response(200,headers={"content-type":"video/mp4"},content=bytes_)
    c=wire.MockVideoMedia(httpx.MockTransport(handler))
    target=target_dir/"owned-job.mp4"
    assert asyncio.run(c.store(validate(completed()),PRICE,target))==len(bytes_)
    assert target.read_bytes()==bytes_ and len(got)==1
    with pytest.raises(wire.MediaContractError,match="ARTIFACT_TARGET"):
        asyncio.run(c.store(validate(completed()),PRICE,target))
    assert len(got)==1 and len(list(target_dir.iterdir()))==2


def test_live_transport_not_allowed():
    with pytest.raises(TypeError,match="OFFLINE_TRANSPORT"):
        wire.MockVideoMedia(httpx.AsyncHTTPTransport())


def test_stream_without_length_cannot_exceed_artifact_cap(tmp_path):
    class LargeStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            chunk = b"x" * (1024 * 1024)
            for _ in range(wire.MAX_MP4_BYTES // len(chunk) + 2):
                yield chunk

    target_dir = tmp_path / "video-output"
    target_dir.mkdir()
    client = wire.MockVideoMedia(httpx.MockTransport(lambda req: httpx.Response(
        200, headers={"content-type":"video/mp4"}, stream=LargeStream(),
    )))
    with pytest.raises(wire.MediaContractError, match="ARTIFACT_OVER_LIMIT"):
        asyncio.run(client.store(validate(completed()), PRICE, target_dir / "clip.mp4"))
    assert not list(target_dir.iterdir())
