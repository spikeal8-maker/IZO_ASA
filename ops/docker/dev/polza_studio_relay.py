"""Opt-in Polza Studio sidecar. Reuse the fixed-origin JSON transport."""
from __future__ import annotations

import http.client
import json
import math
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit, unquote

from polza_image_relay import CDN_HOST, CONTROL, ID, KEY, PATH, TLS, Handler, Server, _unique, error, forward

SOCKET = Path("/run/izo-polza-studio/polza-studio.sock")
MODEL = re.compile(r"[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*){0,3}", re.ASCII | re.I)


def route_for(model):
    if model=="grok-imagine-video-1-5":
        return "mie"
    if (len(model)>128 or not MODEL.fullmatch(model)
            or model in ("bytedance/seedream-4","google/gemini-2.5-flash-image")):
        raise ValueError
    return "falai" if model=="tripo3d/h3.1" else "mie"


LIMIT = 20 * 1024 * 1024


def validate(raw):
    obj = json.loads(raw, object_pairs_hook=_unique)
    if set(obj) != {"async", "input", "model", "provider"} or obj["async"] is not True:
        raise ValueError
    route = route_for(obj["model"])
    prompt = obj["input"]["prompt"]
    if obj["model"]=="grok-imagine-video-1-5":
        frame, = obj["input"]["images"]
        if (not re.fullmatch(r"data:image/(jpeg|webp|png);base64,[A-Za-z0-9+/]+=*",frame)
                or obj["input"] != {"images":[frame],"prompt":prompt,"resolution":"480p","duration":1,"aspect_ratio":"16:9"}):
            raise ValueError
        obj["input"]={"prompt":prompt}
    if (not set(obj["input"]) <= {"prompt","aspect_ratio","quality"}
            or obj["input"].get("aspect_ratio","1:1")!="1:1" or obj["input"].get("quality","basic")!="basic" or not isinstance(prompt, str)
            or not prompt.strip() or len(prompt) > 1024 or CONTROL.search(prompt)):
        raise ValueError
    price = obj["provider"]["max_price"]["request"]
    if (type(price) not in (int, float) or not math.isfinite(price) or not 0 < price <= 100000
            or obj["provider"] != {"only": [route], "max_price": {"request": price}, "allow_fallbacks": False}):
        raise ValueError


def artifact(ident, index, auth):
    status, payload = forward("GET", PATH + "/" + ident, auth, None)
    if status != 200:
        raise ValueError
    result = json.loads(payload, object_pairs_hook=_unique)
    if (result["object"] != "media.generation" or result["id"] != ident
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:-]{0,127}",result["model"]) or result["status"] != "completed"):
        raise ValueError
    records = result["data"]
    item = (records if isinstance(records, list) else [records])[index]
    value = item.get("url") or item.get("model_url") or item.get("audio_url") or item.get("video_url")
    if not isinstance(value, str) or not value.isascii() or CONTROL.search(value) or len(value) > 4096:
        raise ValueError
    url = urlsplit(value)
    decoded = unquote(url.path, errors="strict")
    if (url.scheme != "https" or url.netloc != CDN_HOST or not url.path.startswith("/f/")
            or url.fragment or "\\" in decoded or "%" in decoded or CONTROL.search(decoded)
            or any(part in {"", ".", ".."} for part in decoded[1:].split("/"))):
        raise ValueError
    conn = http.client.HTTPSConnection(CDN_HOST, 443, timeout=12, context=TLS)
    try:
        conn.request("GET", url.path + ("?" + url.query if url.query else ""), headers={"Accept-Encoding": "identity"})
        response = conn.getresponse()
        if response.status != 200 or response.getheader("Content-Encoding", "identity") != "identity":
            raise ValueError
        data = response.read(LIMIT+1)
        if not data or len(data)>LIMIT:
            raise ValueError
        return data
    finally:
        conn.close()


class Studio(Handler):
    enabled = False

    def serve(self):
        if self.headers.get_all("Host") != ["polza-studio.invalid"]:
            raise ValueError
        if self.command == "GET" and self.path == "/healthz":
            return self.reply(200, b"{}")
        if not self.enabled:
            return self.reply(503, error("STUDIO_DISABLED"))
        if self.command=="GET" and self.path=="/studio/video-modes":
            sales = os.getenv("IZO_POLZA_VIDEO_SALES_ENABLED") == "1"
            frame = sales and os.getenv("IZO_POLZA_STUDIO_I2V_ENABLED") == "1"
            return self.reply(200, json.dumps({"text": sales, "frame": frame}).encode())
        if self.command=="GET" and self.path=="/studio/ready-v3":
            import polza_tool_transport
            return self.reply(204,b"")
        if self.command == "GET" and self.path == "/readyz":
            return self.reply(204, b"")
        auth, = self.headers.get_all("Authorization") or []
        if not KEY.fullmatch(auth) or any(self.headers.get_all(k) for k in ("Transfer-Encoding","Cookie","Proxy-Authorization")):
            raise ValueError
        if self.command=="POST" and self.path=="/studio/run":
            from polza_tool_transport import run
            length,=self.headers.get_all("Content-Length") or []
            if not re.fullmatch(r"[1-9][0-9]{0,6}",length) or int(length)>7600000 or self.headers.get_all("Content-Type")!=["application/json"]:
                raise ValueError
            return self.reply(*run(self.rfile.read(int(length)),auth))
        if self.command == "POST" and self.path == PATH:
            length, = self.headers.get_all("Content-Length") or []
            if not re.fullmatch(r"[1-9][0-9]{0,6}", length) or int(length)>4210000 or self.headers.get_all("Content-Type") != ["application/json"]:
                raise ValueError
            raw = self.rfile.read(int(length))
            validate(raw)
            return self.reply(*forward("POST", PATH, auth, raw))
        if self.command != "GET" or self.headers.get_all("Content-Length") not in (None, ["0"]):
            raise ValueError
        if self.path.startswith(PATH+"/") and ID.fullmatch(self.path[len(PATH)+1:]):
            return self.reply(*forward("GET", self.path, auth, None))
        match = re.fullmatch(r"/artifact/([^/]+)/([01])", self.path)
        if match and ID.fullmatch(match[1]):
            return self.reply(200, artifact(match[1],int(match[2]),auth), "application/octet-stream")
        raise ValueError

    def dispatch(self):
        try:
            self.serve()
        except Exception:
            self.reply(502, error("STUDIO_UNAVAILABLE"))

    do_GET = dispatch
    do_POST = dispatch


if __name__ == "__main__":
    directory = SOCKET.parent.lstat()
    if not stat.S_ISDIR(directory.st_mode) or (directory.st_uid, directory.st_gid, stat.S_IMODE(directory.st_mode)) != (10014,10001,0o750):
        raise SystemExit("STUDIO_DIRECTORY_INVALID")
    if SOCKET.exists() or SOCKET.is_symlink():
        previous = SOCKET.lstat()
        if not stat.S_ISSOCK(previous.st_mode) or previous.st_uid != 10014:
            raise SystemExit("STUDIO_SOCKET_INVALID")
        SOCKET.unlink()
    Studio.enabled = os.getenv("POLZA_STUDIO_RELAY_ENABLE") == "1"
    os.umask(0o117)
    with Server(str(SOCKET), Studio) as server:
        SOCKET.chmod(0o660)
        server.serve_forever()
