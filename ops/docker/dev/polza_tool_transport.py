"""Fixed-destination studio calls. Never accept paths or remote file URLs."""
import http.client
import json
import os
import re
import time
import uuid

from polza_profiles import compile_profile, PATHS, IMAGES
from polza_catalog_relay import fetch_catalog
from polza_image_relay import HOST, TLS, _unique


def request(item, obj):
    profile,cap=compile_profile(item)
    if obj["profile"]!=profile or obj["cap"]!=cap or obj["model"]!=item["id"]:
        raise ValueError
    kind=profile["operation"]
    restriction={"only":[profile["route"]],"allow_fallbacks":False,"max_price":{"request":float(cap)}}
    params={"model":item["id"],"provider":restriction}
    prompt=obj["prompt"]
    files=obj["uploads"]
    frame=obj["frame"]
    if (not isinstance(prompt,str) or len(prompt)>profile["limit"] or (profile["prompt"] and not prompt.strip())
            or set(files)!=set(profile["uploads"]) or not isinstance(obj["question"],str)
            or len(obj["question"])>240 or bool(obj["question"].strip())!=(kind=="classification")):
        raise ValueError
    if frame is not None and not profile["frame"]:
        raise ValueError
    if kind=="video" and (os.getenv("IZO_POLZA_VIDEO_SALES_ENABLED")!="1" or (
            (frame is not None or files) and os.getenv("IZO_POLZA_STUDIO_I2V_ENABLED")!="1")):
        raise ValueError
    for key,value in list(files.items())+([("images",frame)] if frame is not None else []):
        mime="image/(?:jpeg|png|webp)" if key in (*IMAGES,"images") else "video/mp4" if key=="videos" else "audio/(?:x-)?wav"
        if not re.fullmatch("data:"+mime+";base64,[A-Za-z0-9+/]+={0,2}",value):
            raise ValueError
    if kind=="chat":
        if (os.getenv("IZO_POLZA_CHAT_CATALOG_ENABLED")!="1" or os.getenv("POLZA_CHAT_RELAY_MODELS","").strip()
                or not {"internal_reasoning_per_million","tiers","overrides"}.intersection(item["top_provider"]["pricing"])
                and item["endpoints"]==["/api/v1/chat/completions"]
                and item.get("architecture",{}).get("output_modalities",item.get("output_modalities"))==["text"]):
            raise ValueError
        params.update(messages=[{"role":"user","content":prompt}],max_tokens=512,stream=False)
    elif kind=="classification":
        params.update(state=prompt,questions={"decision":{"type":"noul","instructions":obj["question"]}})
    elif kind=="embedding":
        params.update(input=prompt,encoding_format="float")
    elif kind=="tts":
        params.update(input=prompt,response_format="mp3",**profile["defaults"])
    elif kind=="stt":
        boundary=uuid.uuid4().hex
        params["provider"]=json.dumps(restriction)
        params["file"]=files["recording"]
        payload="".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                        for k,v in params.items())+f"--{boundary}--\r\n"
        return "/api/v1/audio/transcriptions","multipart/form-data; boundary="+boundary,payload.encode()
    else:
        inputs=dict(profile["defaults"])
        if prompt:
            inputs["prompt"]=prompt
        if frame:
            inputs["images"]=[frame]
        if "audio1" in files:
            inputs["uploadUrlList"]=[files["audio1"],files["audio2"]]
        else:
            for key,value in files.items():
                inputs[key]=[value] if key in ("images","videos") else value
        params.update({"async":True,"input":inputs})
    return "/api/v1/"+PATHS.get(kind,"media"),"application/json",json.dumps(params).encode()


def run(raw,auth):
    declined=(200,b'{"rejected":true}')
    try:
        obj=json.loads(raw,object_pairs_hook=_unique)
        status,body=fetch_catalog(time.monotonic()+6)
        if status!=200:
            return declined
        rows=json.loads(body,object_pairs_hook=_unique)["data"]
        item,=[row for row in rows if row["id"]==obj["model"]]
        path,mime,payload=request(item,obj)
    except Exception:
        return declined
    conn=http.client.HTTPSConnection(HOST,443,timeout=80,context=TLS)
    try:
        conn.request("POST",path,body=payload,headers={"Authorization":auth,"Content-Type":mime,"Accept-Encoding":"identity"})
        res=conn.getresponse()
        if res.status in (400,401,402,403,404,413,415,422,429):
            return declined
        if res.status not in (200,201,202) or res.getheader("Content-Encoding","identity")!="identity":
            raise ValueError
        data=res.read(8388609)
        if len(data)>8388608:
            raise ValueError
        result=json.loads(data,object_pairs_hook=_unique)
        if not isinstance(result,dict) or "rejected" in result:
            raise ValueError
        return 200,data
    finally:
        conn.close()
