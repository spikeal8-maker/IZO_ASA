"""Private, opt-in Polza Studio transport. Never connect to a public host here."""
from __future__ import annotations

import asyncio
import base64
import json
import math
from decimal import Decimal, InvalidOperation
import os
import re
import struct
from pathlib import Path
from uuid import uuid4

import httpx

from .polza import extract_polza_actual_cost_rub
from .polza_media import _checked_id
from ..services.polza_studio import money

SOCKET = "/run/izo-polza-studio/polza-studio.sock"
ORIGIN = "http://polza-studio.invalid"
LIMIT = 20 * 1024 * 1024


def enabled():
    return os.getenv("IZO_POLZA_STUDIO_ENABLED") == "1" and os.getenv("IZO_POLZA_STUDIO_UNIX_SOCKET") == SOCKET


def check_frame(value):
    from PIL import Image
    from io import BytesIO
    if not isinstance(value, str) or not value.startswith("data:image/") or len(value)>4200000:
        raise ValueError
    prefix, data=value.split(",",1)
    with Image.open(BytesIO(base64.b64decode(data,validate=True))) as image:
        if (image.format not in ("PNG","JPEG","WEBP") or image.width*image.height>16777216
                or prefix != "data:image/"+image.format.lower()+";base64"):
            raise ValueError
        image.verify()


def body(quote, prompt, frame=None):
    model = quote["model"]
    route = quote["profile"]["route"]
    inputs = {"prompt": prompt, **quote["profile"]["defaults"]}
    if frame:
        inputs["images"]=[frame]
    return {"model": model, "async": True, "input": inputs,
            "provider": {"only": [route], "allow_fallbacks": False,
                         "max_price": {"request": float(money(quote["cost"]))}}}


def _fail_json_constant(_):
    raise ValueError("nonfinite JSON")


def _unique_json_fields(pairs):
    obj = {}
    for name, value in pairs:
        if name in obj:
            raise ValueError("duplicate JSON field")
        obj[name] = value
    return obj


def _receipt_money_number(value):
    if value is None:
        return None
    if type(value) not in (str, int, Decimal):
        raise ValueError("invalid receipt amount")
    raw = str(value)
    if len(raw) > 96 or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]{1,3})?", raw, re.ASCII):
        raise ValueError("invalid receipt amount")
    amount = Decimal(raw)
    if abs(amount.as_tuple().exponent) > 64 or amount.adjusted() > 12:
        raise ValueError("unbounded receipt amount")
    return amount


def _normal_json(value):
    if type(value) is Decimal:
        restored = float(value)
        if not math.isfinite(restored):
            raise ValueError("number out of range")
        return restored
    if isinstance(value, dict):
        return {k: _normal_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normal_json(v) for v in value]
    return value


def _decode_result(payload):
    try:
        obj = json.loads(payload.decode("utf-8"), parse_float=Decimal,
                         parse_constant=_fail_json_constant, object_pairs_hook=_unique_json_fields)
        if not isinstance(obj, dict):
            raise ValueError("invalid studio response")
        usage = obj.get("usage")
        if isinstance(usage, dict):
            monetary = {k: _receipt_money_number(usage.pop(k)) for k in ("cost_rub", "cost") if k in usage}
            restored = _normal_json(obj)
            restored["usage"].update(monetary)
            return restored
        return _normal_json(obj)
    except (InvalidOperation, RecursionError, OverflowError) as exc:
        raise ValueError("invalid studio response") from exc


class Relay:
    def __init__(self, key):
        self.key = key

    async def request(self, path, *, payload=None, binary=False):
        if not enabled() or not re.fullmatch(r"pza_[A-Za-z0-9_-]{8,508}", self.key or ""):
            raise ValueError("unavailable")
        transport = httpx.AsyncHTTPTransport(uds=SOCKET, retries=0, trust_env=False)
        headers = {} if path in ("/studio/ready-v3", "/studio/video-modes") else {"Authorization": "Bearer " + self.key}
        async with asyncio.timeout(100 if path=="/studio/run" else 35 if binary else 16):
            async with httpx.AsyncClient(transport=transport, trust_env=False, timeout=95 if path=="/studio/run" else 30) as client:
                async with client.stream("POST" if payload else "GET", ORIGIN + path, headers=headers, json=payload) as res:
                    res.raise_for_status()
                    if path == "/studio/ready-v3":
                        return res.status_code == 204
                    content = bytearray()
                    async for chunk in res.aiter_raw():
                        if len(content) + len(chunk) > (LIMIT if binary else 8388608 if path=="/studio/run" else 131072):
                            raise ValueError("oversized")
                        content.extend(chunk)
                    return bytes(content) if binary else _decode_result(content)

    async def ready(self):
        try:
            return await self.request("/studio/ready-v3")
        except (ValueError, OSError, TimeoutError, httpx.HTTPError):
            return False

    async def video_modes(self):
        try:
            data = await asyncio.wait_for(self.request("/studio/video-modes"), 3)
            if isinstance(data, dict) and data.get("text") is True:
                return {"text": True, "frame": data.get("frame") is True}
        except (ValueError, OSError, TimeoutError, httpx.HTTPError):
            pass
        return {"text": False, "frame": False}

    async def submit(self, job):
        if job["price"]["profile"].get("operation"):
            payload={k:job[k] for k in ("model","prompt","frame","uploads","question")}
            payload.update(profile=job["price"]["profile"],cap=job["price"]["cost"])
            return await self.request("/studio/run",payload=payload)
        return await self.request("/api/v1/media", payload=body(job["price"], job["prompt"], job.get("frame")))

    async def status(self, ident):
        return await self.request("/api/v1/media/" + _checked_id(ident))

    async def download(self, ident, index):
        return await self.request(f"/artifact/{_checked_id(ident)}/{index}", binary=True)


def validate(result, job):
    if (not isinstance(result, dict) or result.get("object") != "media.generation"
            or result.get("model") != job["model"] or result.get("status") not in ("pending", "processing", "completed", "failed")):
        raise ValueError("invalid result")
    ident = _checked_id(result.get("id"))
    if job["supplier"] and job["supplier"] != ident:
        raise ValueError("unexpected job")
    return ident


def receipt(result, job):
    amount = extract_polza_actual_cost_rub(result)
    if amount is None or amount <= 0 or amount > money(job["price"]["cost"]):
        raise ValueError("unconfirmed cost")
    records = result.get("data")
    records = records if isinstance(records, list) else [records]
    if not 1 <= len(records) <= (2 if job["kind"] == "music" else 1) or not all(isinstance(item, dict) for item in records):
        raise ValueError("invalid output count")
    return format(amount, "f"), len(records)


def extension(kind, data):
    if not 32 <= len(data) <= LIMIT:
        raise ValueError("invalid size")
    if kind == "3d" and data[:4] == b"glTF":
        version, size, length, chunk = struct.unpack_from("<IIII", data, 4)
        if version == 2 and size == len(data) and chunk == 0x4E4F534A and 0 < length < len(data) - 20:
            scene = json.loads(data[20:20+length])
            if scene.get("meshes") and not any("uri" in entry for key in ("buffers", "images") for entry in scene.get(key, [])):
                return "glb"
    if kind == "video" and data[4:8]==b"ftyp" and b"moov" in data and b"mdat" in data:
        return "mp4"
    if kind=="tts" and data[:4]==b"RIFF" and data[8:12]==b"WAVE":
        return "wav"
    if kind in ("music","tts") and (data.startswith(b"ID3") or data[:2] in (b"\xff\xfb", b"\xff\xf3")):
        return "mp3"
    if kind == "image":
        from io import BytesIO
        from PIL import Image
        with Image.open(BytesIO(data)) as img:
            if img.width * img.height <= 16777216 and img.format in ("JPEG", "PNG", "WEBP"):
                img.verify()
                return img.format.lower()
    raise ValueError("invalid artifact")


def save(directory: Path, job, index, data):
    suffix = extension(job["kind"], data)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = f"{job['id']}-{index}.{suffix}"
    temp = directory / (uuid4().hex + ".partial")
    try:
        temp.write_bytes(data)
        temp.replace(directory / name)
    finally:
        temp.unlink(missing_ok=True)
    return name
