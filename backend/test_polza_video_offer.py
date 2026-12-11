from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.services.polza_video_offer import ExactVideoQuote, UnsupportedOffer, quote, wire_body


MODEL = {"id":"grok-imagine-video-1-5","type":"video",
         "endpoints":["/api/v1/media","/api/v1/media/:id/operations"],
         "parameters":{"resolution":{"values":["480p","720p"]},"aspect_ratio":{"values":["16:9","auto"]},
                       "duration":{"min":1,"max":15,"default":8},"prompt":{"required":True,"max_length":4096}},
         "top_provider":{"name":"mie","pricing":{"currency":"RUB","unitParam":"duration","tiers":[
             {"conditions":[],"cost_rub":"3.03750000"},
             {"conditions":["resolution=480p"],"cost_rub":"1.62000000"},
             {"conditions":["resolution=720p"],"cost_rub":"3.03750000"}]}}}
NOW = datetime(2026,12,11,17,45,tzinfo=timezone.utc)


def test_native_explicit_condition_and_known_worst_cost():
    result = quote([MODEL],fetched_at=NOW,now=NOW)
    assert isinstance(result,ExactVideoQuote)
    assert result.clip_rub == Decimal("1.62")
    assert result.highest_known_clip_rub == Decimal("3.0375")
    assert len(result.fingerprint) == 64
    assert result.fingerprint != quote([MODEL],fetched_at=NOW-timedelta(seconds=1),now=NOW).fingerprint


def test_send_explicit_one_second_never_inherit_default_eight_seconds():
    assert wire_body(" sky ") == {"model":"grok-imagine-video-1-5","async":True,
        "provider":{"only":["mie"],"allow_fallbacks":False,"max_price":{"request":3.5}},
        "input":{"prompt":"sky","resolution":"480p","aspect_ratio":"16:9","duration":1}}


@pytest.mark.parametrize("prompt",[""," ","a\nb","x"*1201])
def test_bad_prompt(prompt):
    with pytest.raises(ValueError,match="VIDEO_PROMPT_INVALID"): wire_body(prompt)


@pytest.mark.parametrize("delta",[timedelta(seconds=1),-timedelta(hours=6,seconds=1)])
def test_bad_catalog_age(delta):
    with pytest.raises(UnsupportedOffer,match="STALE"): quote([MODEL],fetched_at=NOW+delta,now=NOW)


@pytest.mark.parametrize(("path","replacement"), [
    (("top_provider","name"),"unknown"),(("top_provider","pricing","currency"),"USD"),
    (("top_provider","pricing","unitParam"),"count"),(("parameters","duration","min"),2),
    (("parameters","resolution","values"),["720p"]),(("endpoints",),["/other"]),
    (("top_provider","pricing","tiers"),[{"conditions":[],"cost_rub":"0.001"}]*3),
    (("top_provider","pricing","tiers",1,"conditions"),["resolution=480p","duration=1"]),
    (("top_provider","pricing","tiers",1,"cost_rub"),"-1"),
])
def test_changed_supplier_profile_does_not_get_a_price(path,replacement):
    row=deepcopy(MODEL); selected=row
    for part in path[:-1]: selected=selected[part]
    selected[path[-1]]=replacement
    with pytest.raises(UnsupportedOffer): quote([row],fetched_at=NOW,now=NOW)


def test_duplicate_model_rows_do_not_get_a_price():
    with pytest.raises(UnsupportedOffer): quote([MODEL,MODEL],fetched_at=NOW,now=NOW)


def test_price_jump_rejects_smoke_even_if_selected_tier_is_unchanged():
    row=deepcopy(MODEL)
    row["top_provider"]["pricing"]["tiers"][0]["cost_rub"]="3.51"
    with pytest.raises(UnsupportedOffer,match="VIDEO_SMOKE_PRICE_ABOVE_CAP"):
        quote([row],fetched_at=NOW,now=NOW)
