"""Input validation and direct (non-media) Polza replies."""
import base64
import io
import json
import math
import re
import os
import struct
import wave

from . import polza_studio as wire
from ..services.polza_profiles import PATHS
from ..services.polza_studio import VIDEO


def validate(command, profile):
    files = command.uploads
    if set(files) != set(profile.get("uploads", [])):
        raise ValueError
    if bool(command.question.strip()) != (profile.get("operation") == "classification"):
        raise ValueError
    if profile.get("prompt", True) and not command.prompt.strip():
        raise ValueError
    if sum(map(len, files.values())) + len(command.frame or "") > 7500000:
        raise ValueError
    if command.model == VIDEO:
        wire.check_frame(command.frame)
    elif command.frame is not None:
        if not profile.get("frame") or os.getenv("IZO_POLZA_STUDIO_I2V_ENABLED") != "1":
            raise ValueError
        wire.check_frame(command.frame)
    for name,value in files.items():
        if name in ("recording","audio1","audio2"):
            prefix,encoded = value.split(",",1)
            if prefix not in ("data:audio/wav;base64","data:audio/x-wav;base64"):
                raise ValueError
            with wave.open(io.BytesIO(base64.b64decode(encoded,validate=True))) as audio:
                n = audio.getnframes()
                if not 0 < n <= 60*audio.getframerate() or audio.getnchannels()!=1 or audio.getsampwidth()!=2:
                    raise ValueError
                if len(audio.readframes(n))!=2*n:
                    raise ValueError
        elif name=="videos":
            if not value.startswith("data:video/mp4;base64,"):
                raise ValueError
            data=base64.b64decode(value.split(",",1)[1],validate=True)
            wire.extension("video", data)
            start=data.index(b"mvhd")+4
            if data[start]!=0:
                raise ValueError
            scale,length=struct.unpack_from(">II",data,start+12)
            if not 0<length<=10*scale:
                raise ValueError
        else:
            wire.check_frame(value)


def direct(result, job, directory):
    kind=job["kind"]
    model=job["model"]
    actual=result.get("model",model)
    matches=actual in (model,model.rsplit("/",1)[-1])
    if model=="typesafe/jev" and isinstance(actual,str):
        matches=matches or bool(re.fullmatch(r"jev-[0-9]+(?:[.][0-9]+){1,3}",actual))
    if kind not in PATHS or result.get("error") or not matches:
        raise ValueError
    amount=wire.extract_polza_actual_cost_rub(result)
    if amount is None or not 0<amount<=wire.money(job["price"]["cost"]):
        raise ValueError
    receipt={"polzaCostRub":format(amount,"f")}
    if kind=="tts":
        data=base64.b64decode(result["audio"],validate=True)
        return receipt | {"files":[wire.save(directory,job,0,data)]}
    if kind=="chat":
        answer=result["choices"][0]["message"]["content"]
    elif kind=="classification":
        value=result["answers"]["decision"]["noul"]
        if type(value) not in (int,float) or not 0<=value<=1:
            raise ValueError
        answer=str(value)
    elif kind=="embedding":
        vector=result["data"][0]["embedding"]
        if not isinstance(vector,list) or not 1<=len(vector)<=16384 or not all(
                type(x) in (float,int) and math.isfinite(x) for x in vector):
            raise ValueError
        answer=json.dumps(vector)
    else:
        answer=result["text"]
    if not isinstance(answer,str) or not answer.strip() or len(answer)>524288:
        raise ValueError
    return receipt | {"answer":answer}
