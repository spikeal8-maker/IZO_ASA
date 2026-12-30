"""Pure supplier contract shared by catalog import and the isolated studio transport."""
import hashlib
import json
import re
from decimal import Decimal, ROUND_CEILING

NATIVE = {"bytedance/seedream-4", "google/gemini-2.5-flash-image", "grok-imagine-video-1-5"}
PATHS = {"embedding":"embeddings", "classification":"systemone", "chat":"chat/completions",
         "tts":"audio/speech", "stt":"audio/transcriptions"}
PARAMS = {"aspect_ratio","quality","image_resolution","resolution","duration","mode","n","sound",
          "max_images","character_orientation","generate_type","enable_pbr","enable_geometry","texture",
          "quad","pbr","should_texture","enable_animation","enable_rigging","textured_mesh"}
IMAGES = ("image_url","input_image_url","front_image_url","left_image_url","back_image_url")
SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:-]{0,127}\Z")


def amount(value):
    if not isinstance(value,str) or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,8})?",value):
        raise ValueError
    return Decimal(value)


def options(params):
    defaults = {}
    for key,spec in params.items():
        if not isinstance(spec,dict):
            raise ValueError
        if key not in PARAMS:
            if spec.get("required") and key not in (*IMAGES,"prompt","images","videos","uploadUrlList"):
                raise ValueError
            continue
        choices = spec.get("values") or []
        value = spec.get("default")
        if key in ("n","max_images"):
            if not spec.get("min",0)<=1<=spec.get("max",1):
                raise ValueError
            value=1
        if key=="duration" and spec.get("min") and not choices:
            value=spec["min"]
        if value is None and choices:
            value=choices[0]
        if value is None and not spec.get("required"):
            continue
        if not SAFE.fullmatch(str(value)) or (choices and str(value) not in map(str,choices)):
            raise ValueError
        if type(value) not in (str,int,bool):
            raise ValueError
        defaults[key]=value
    return defaults


def tier_cost(pricing, defaults, motion, images):
    values = {k:str(v).lower() for k,v in defaults.items()}
    values.update(has_video=str(motion).lower(),has_multiview_images=str(images>1).lower(),has_custom_face_count="false",
                  has_style="false",input_images_count=str(images))
    matches=[]
    for tier in pricing["tiers"]:
        if set(tier)!={"conditions","cost_rub"} or not isinstance(tier["conditions"],list):
            raise ValueError
        terms=[item.split("=",1) for item in tier["conditions"]]
        if all(values.get(k)==v.lower() for k,v in terms):
            matches.append((len(terms),amount(tier["cost_rub"])))
    rank=max(n for n,_ in matches)
    price,={v for n,v in matches if n==rank}
    unit=pricing.get("unitParam")
    if unit not in (None,"duration","max_images"):
        raise ValueError
    if unit=="duration":
        return price*(10 if motion else int(defaults["duration"]))
    return price


def ceiling(kind, pricing, defaults, motion, limit, images):
    # Fixed profile, one requested output. Usage-priced operations reserve a
    # published maximum; settlement always uses the returned RUB receipt.
    if "tiers" in pricing:
        return tier_cost(pricing,defaults,motion,images)
    if "per_request" in pricing:
        return amount(pricing["per_request"])
    if "video_per_second" in pricing:
        return amount(pricing["video_per_second"])*int(defaults["duration"])
    if kind=="stt" and "stt_per_minute" in pricing:
        return amount(pricing["stt_per_minute"])
    if kind=="tts" and "tts_per_million_characters" in pricing:
        return amount(pricing["tts_per_million_characters"])*limit/1000000
    if kind=="image" and "image_output_per_million" in pricing:
        # Some suppliers meter the output in tokens, others in images.
        outputs=1 if set(pricing)=={"currency","image_output_per_million"} else 4096
        return (amount(pricing["image_output_per_million"])*outputs+
                amount(pricing.get("prompt_per_million","0"))*4608)/1000000
    if "prompt_per_million" not in pricing:
        raise ValueError
    rules=[pricing,*pricing.get("overrides",[])]
    def maximum(key):
        return max(amount(r.get(key,"0")) for r in rules)
    incoming=maximum("prompt_per_million")*(8192 if kind=="stt" else limit*4+1024)
    outgoing=maximum("completion_per_million")*(4096 if kind in ("tts","stt") else 512)
    return (incoming+outgoing+maximum("internal_reasoning_per_million")*2048)/1000000


def compile_profile(record):
    mid,kind=record["id"],record["type"]
    provider=record["top_provider"]
    route=provider["name"]
    pricing=provider["pricing"]
    path="/api/v1/"+PATHS.get(kind,"media")
    if (kind not in (*PATHS,"video","music","image","3d") or mid in NATIVE or not SAFE.fullmatch(mid)
            or not SAFE.fullmatch(route) or record.get("disabled") or provider.get("disabled")
            or path not in record["endpoints"] or pricing["currency"]!="RUB"
            or record.get("providers") or record.get("pricing") is not None):
        raise ValueError
    if pricing.keys()-set(("currency prompt_per_million completion_per_million input_cache_read_per_million "
            "input_cache_write_per_million overrides web_search_per_thousand tiers per_request unitParam billingUnit "
            "image_input_per_million audio_per_million internal_reasoning_per_million input_audio_cache_per_million "
            "stt_per_minute tts_per_million_characters video_per_second image_output_per_million").split()):
        raise ValueError
    params=provider.get("parameters") or {}
    defaults=options(params) if kind not in PATHS else {}
    if kind=="tts" and params.get("voice"):
        voice=params["voice"]
        value=voice.get("default") or (voice.get("values") or [None])[0]
        if not SAFE.fullmatch(value) or (voice.get("values") and value not in voice["values"]):
            raise ValueError
        defaults["voice"]=value
    uploads=[]
    if kind=="3d":
        uploads=[key for key in IMAGES if params.get(key,{}).get("required")]
        if not uploads and not params.get("prompt"):
            raise ValueError
    motion=kind=="video" and bool(params.get("videos",{}).get("required"))
    if motion:
        uploads=["images","videos"]
    if kind=="music" and "uploadUrlList" in params:
        spec=params["uploadUrlList"]
        if not (spec.get("min") or 0)<=2<=spec.get("max",2):
            raise ValueError
        uploads=["audio1","audio2"]
    if kind=="stt":
        uploads=["recording"]
    limit=min(1024,params.get("prompt",{}).get("max_length") or 1024)
    if type(limit) is not int or limit<1:
        raise ValueError
    if len(uploads)>3:
        raise ValueError
    if kind in PATHS:
        supported={"chat":{"messages","max_tokens","stream"},"embedding":{"input","encoding_format"},
                   # Speech API serializes the catalog's prompt alias as input.
                   "tts":{"prompt","input","response_format",*defaults},"stt":{"file"},
                   "classification":{"state","questions"}}[kind]
        if any(spec.get("required") and key not in supported for key,spec in params.items()):
            raise ValueError
    else:
        supported=set(defaults)|set(uploads)|{"prompt"}
        if "audio1" in uploads:
            supported.add("uploadUrlList")
        if any(spec.get("required") and key not in supported for key,spec in params.items()):
            raise ValueError
        for key in ("images","videos"):
            spec=params.get(key,{})
            count=int(key in uploads)
            if not (spec.get("min") or 0)<=count<=spec.get("max",100):
                raise ValueError
    images=sum(key in (*IMAGES,"images") for key in uploads)
    cap=ceiling(kind,pricing,defaults,motion,limit,images)
    frame=kind=="video" and bool(params.get("images",{}).get("max")) and not motion
    if frame:
        cap=max(cap,ceiling(kind,pricing,defaults,motion,limit,1))
    if not 0<cap<=100000:
        raise ValueError
    cap=cap.quantize(Decimal("0.00000001"),rounding=ROUND_CEILING)
    profile=dict(operation=kind,route=route,defaults=defaults,limit=limit,uploads=uploads,
                 frame=frame,
                 prompt=not uploads or bool(params.get("prompt",{}).get("required")),
                 rateHash=hashlib.sha256(json.dumps(pricing,sort_keys=True).encode()).hexdigest())
    return profile,format(cap,"f")


def _verified_video_rate(pricing, profile):
    """Additional evidence for refreshing an existing publication, outside the wire profile."""
    keys = set(pricing)
    if keys not in ({"currency", "tiers"}, {"currency", "tiers", "unitParam"}):
        return False
    if "unitParam" in pricing and pricing["unitParam"] != "duration":
        return False
    defaults = profile["defaults"]
    if (pricing["currency"] != "RUB" or not isinstance(pricing["tiers"], list)
            or not re.fullmatch(r"[1-9][0-9]?", str(defaults.get("duration")))
            or not defaults.get("resolution")):
        return False
    seen = set()
    for tier in pricing["tiers"]:
        if amount(tier["cost_rub"]) <= 0:
            return False
        conditions = tuple(sorted(tier["conditions"]))
        names = {term.partition("=")[0] for term in conditions}
        if (len(names) != len(conditions) or conditions in seen
                or not names <= {"duration", "resolution", "has_video"}
                or any(not re.fullmatch(r"(?:resolution=[0-9]+[pk]|duration=[1-9][0-9]?|has_video=true|has_video=false)", term)
                       for term in conditions)):
            return False
        seen.add(conditions)
    if profile["route"] == "falai":
        return (pricing.get("unitParam") == "duration" and () in seen
                and ("resolution=" + defaults["resolution"],) in seen)
    return () in seen


def extend(raw, rows):
    index={}
    for item in raw.get("data",raw.get("models",[])):
        if isinstance(item,dict) and isinstance(item.get("id"),str):
            key=item["id"]
            index[key]=item if key not in index else None
    for row in rows:
        key=row.get("upstreamId")
        if not key or row.get("studioInput") or row.get("catalogChatRoute"):
            continue
        try:
            item=index[key]
            if item["type"]!=row["modelType"] or row["id"]!="polza:"+key:
                continue
            row["studioInput"],row["studioCostRub"]=compile_profile(item)
            if item["type"] == "video" and _verified_video_rate(item["top_provider"]["pricing"], row["studioInput"]):
                row["studioVideoRateVerified"] = True
        except (TypeError,KeyError,IndexError,AttributeError,ArithmeticError,ValueError):
            continue
    return rows
