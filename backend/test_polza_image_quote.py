from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import sqlite3

import pytest

from app.services.polza_catalog import CATALOG_SETTINGS_KEY
from app.services.polza_image_quote import MODEL_ID, NANO_BANANA_ID, SETTINGS_KEY, image_policy_key, quote_image

NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
BASE_POLICY = {"enabled": True, "plans": ["plus"], "retailRub": "4.01", "creditRub": "0.5", "supplierCapRub": "3.25"}
BASE_MODEL = {"id": MODEL_ID, "upstreamId":"bytedance/seedream-4", "provider":"polza", "modelType":"image",
              "currency":"RUB", "pricingConditional":False,"quotedUnits":[{"unit":"per_request","amount":"3.00"}]}


def db(*, policy=BASE_POLICY, model=BASE_MODEL, observed=NOW, error=None):
    c=sqlite3.connect(":memory:")
    c.execute("CREATE TABLE admin_settings(key TEXT PRIMARY KEY, value_json TEXT)")
    if policy is not None:
        c.execute("INSERT INTO admin_settings VALUES (?,?)",(SETTINGS_KEY,json.dumps(policy)))
    snap={"revision":4,"lastError":error,"fetchedAt":observed.isoformat(),"rows":[model]}
    c.execute("INSERT INTO admin_settings VALUES (?,?)",(CATALOG_SETTINGS_KEY,json.dumps(snap)))
    return c


def test_exact_native_rub_quote_rounds_credit_at_end():
    quote=quote_image(db(),plan="plus",now=NOW)
    assert quote.supplier_rub==Decimal("3.00") and quote.tokens==9
    assert quote.ledger_snapshot()["quote_rub"]=="3"
    assert quote.ledger_snapshot()["unit"]=="image"
    assert quote.ledger_snapshot()["currency"]=="RUB"


@pytest.mark.parametrize("opts,plan,code",[
    ({"policy":None},"plus","DISABLED"),
    ({"policy":BASE_POLICY|{"enabled":False}},"plus","DISABLED"),
    ({},"mini","PLAN_UNAVAILABLE"),
    ({"observed":NOW-timedelta(hours=7)},"plus","CATALOG_STALE"),
    ({"observed":NOW+timedelta(seconds=1)},"plus","CATALOG_STALE"),
    ({"model":BASE_MODEL|{"pricingConditional":True}},"plus","UNVERIFIED_PRICE"),
    ({"model":BASE_MODEL|{"currency":"USD"}},"plus","UNVERIFIED_PRICE"),
    ({"model":BASE_MODEL|{"quotedUnits":[{"unit":"video_per_second","amount":"1"}]}},"plus","UNVERIFIED_PRICE"),
    ({"model":BASE_MODEL|{"quotedUnits":[{"unit":"per_request","amount":"0"}]}},"plus","UNVERIFIED_PRICE"),
    ({"model":BASE_MODEL|{"quotedUnits":[{"unit":"per_request","amount":"3.99"}]}},"plus","ABOVE_CONFIGURED_PRICE"),
])
def test_preflight_fails_closed(opts,plan,code):
    with pytest.raises(ValueError,match=code):
        quote_image(db(**opts),plan=plan,now=NOW)

def test_nano_banana_requires_own_policy_and_exact_catalog_identity():
    model = BASE_MODEL | {"id": NANO_BANANA_ID, "upstreamId": NANO_BANANA_ID.removeprefix("polza:"),
                         "quotedUnits": [{"unit": "per_request", "amount": "2.90"}]}
    conn = db(model=model)
    with pytest.raises(ValueError, match="DISABLED"):
        quote_image(conn, plan="plus", now=NOW, model_id=NANO_BANANA_ID)
    conn.execute("INSERT INTO admin_settings VALUES (?,?)",
                 (image_policy_key(NANO_BANANA_ID), json.dumps(BASE_POLICY | {"retailRub": "4.84"})))
    quote = quote_image(conn, plan="plus", now=NOW, model_id=NANO_BANANA_ID)
    assert quote.supplier_rub == Decimal("2.90") and quote.tokens == 10
    assert quote.ledger_snapshot()["model_id"] == NANO_BANANA_ID
    with pytest.raises(ValueError, match="UNVERIFIED_PRICE"):
        quote_image(conn, plan="plus", now=NOW)
    with pytest.raises(ValueError, match="MODEL_UNSUPPORTED"):
        quote_image(conn, plan="plus", now=NOW, model_id="polza:unrouted/model")


def test_admission_quotes_are_owner_scoped_without_changing_billing(monkeypatch):
    from types import SimpleNamespace
    from app.services import polza_image_runtime as runtime

    conn = db(observed=datetime.now(timezone.utc))
    conn.execute("CREATE TABLE users(id TEXT PRIMARY KEY, plan TEXT)")
    conn.executemany("INSERT INTO users VALUES (?, 'plus')", [("fixture-a",), ("fixture-b",)])
    env = {"IZO_POLZA_IMAGE_ADMISSION_ENABLED": "1", runtime.SOCKET_ENV: runtime.SOCKET_PATH}
    monkeypatch.setattr(runtime, "os", SimpleNamespace(
        getenv=env.get, stat=lambda _: SimpleNamespace(st_mode=0o140000),
    ))
    monkeypatch.setattr(runtime, "PolzaImagePrivateTransport", lambda **_: object())
    req = SimpleNamespace(mode="text_to_image", modelProfile=MODEL_ID, prompt="A synthetic image prompt",
                          width=1024, height=1024, inputImage1=None, inputImage2=None, inputImages=[],
                          maskImage=None, outpaintMask=None, canvas=None, outpaint=None,
                          loras=[], negativePrompt="")
    def preview(owner, expected=None):
        return runtime.admission_preflight(conn, req=req, user_id=owner, expected_quote=expected,
                                           api_key="fixture_only")

    a, b = preview("fixture-a"), preview("fixture-b")
    assert a.fingerprint != b.fingerprint
    assert a.ledger_snapshot() == b.ledger_snapshot() == quote_image(conn, plan="plus").ledger_snapshot()
    assert a.tokens == b.tokens == 9
    assert preview("fixture-a", a.fingerprint).fingerprint == a.fingerprint
    assert preview("fixture-b", b.fingerprint).fingerprint == b.fingerprint
    with pytest.raises(PermissionError, match="POLZA_IMAGE_QUOTE_CHANGED"):
        preview("fixture-b", a.fingerprint)
    assert a.fingerprint != quote_image(conn, plan="plus").fingerprint


def test_nano_banana_generic_quote_refuses_even_legacy_configured_owner(monkeypatch):
    from types import SimpleNamespace
    from app.services import polza_image_runtime as runtime

    model = BASE_MODEL | {"id": NANO_BANANA_ID, "upstreamId": NANO_BANANA_ID.removeprefix("polza:"),
                         "quotedUnits": [{"unit": "per_request", "amount": "2.90"}]}
    conn = db(model=model, observed=datetime.now(timezone.utc))
    conn.execute("INSERT INTO admin_settings VALUES (?,?)",
                 (image_policy_key(NANO_BANANA_ID), json.dumps(BASE_POLICY | {"retailRub": "4.84"})))
    conn.execute("CREATE TABLE users(id TEXT PRIMARY KEY, plan TEXT)")
    conn.executemany("INSERT INTO users VALUES (?, 'plus')", [("fixture-qa",), ("fixture-other",)])
    env = {"IZO_POLZA_IMAGE_ADMISSION_ENABLED": "1", "IZO_POLZA_NANO_BANANA_ADMISSION_ENABLED": "1",
           "IZO_POLZA_NANO_BANANA_QA_OWNER": "fixture-qa", runtime.SOCKET_ENV: runtime.SOCKET_PATH}
    monkeypatch.setattr(runtime, "os", SimpleNamespace(
        getenv=env.get, stat=lambda _: SimpleNamespace(st_mode=0o140000),
    ))
    monkeypatch.setattr(runtime, "PolzaImagePrivateTransport", lambda **_: object())
    req = SimpleNamespace(mode="text_to_image", modelProfile=NANO_BANANA_ID, prompt="Green square",
                          width=1024, height=1024, inputImage1=None, inputImage2=None, inputImages=[],
                          maskImage=None, outpaintMask=None, canvas=None, outpaint=None,
                          loras=[], negativePrompt="")
    with pytest.raises(PermissionError, match="POLZA_IMAGE_DISABLED"):
        runtime.admission_preflight(conn, req=req, user_id="fixture-qa", expected_quote=None, api_key="fixture_only")
    with pytest.raises(PermissionError, match="POLZA_IMAGE_DISABLED"):
        runtime.admission_preflight(conn, req=req, user_id="fixture-other", expected_quote=None, api_key="fixture_only")


def test_private_nano_quote_skips_only_publication_and_keeps_saved_draft_untouched():
    from app.services.polza_image_quote import quote_closed_nano25, published_image_policy

    observed = datetime.now(timezone.utc)
    model = BASE_MODEL | {"id": NANO_BANANA_ID, "upstreamId": NANO_BANANA_ID.removeprefix("polza:"),
                         "quotedUnits": [{"unit": "per_request", "amount": "2.90"}]}
    conn = db(model=model, observed=observed)
    key = image_policy_key(NANO_BANANA_ID)
    draft = BASE_POLICY | {"enabled":False, "plans":["mini","plus","pro"], "retailRub":"4.84",
                           "creditRub":"0.50", "supplierCapRub":"2.90"}
    conn.execute("INSERT INTO admin_settings VALUES (?,?)", (key,json.dumps(draft)))
    original = conn.execute("SELECT value_json FROM admin_settings WHERE key=?", (key,)).fetchone()[0]
    private = quote_closed_nano25(conn, plan="mini", now=observed)
    assert (private.supplier_rub,private.retail_rub,private.tokens) == (Decimal("2.90"),Decimal("4.84"),10)
    assert conn.execute("SELECT value_json FROM admin_settings WHERE key=?", (key,)).fetchone()[0] == original
    with pytest.raises(ValueError,match="POLZA_IMAGE_DISABLED"):
        published_image_policy(conn,model_id=NANO_BANANA_ID)
    with pytest.raises(ValueError,match="POLZA_IMAGE_DISABLED"):
        quote_image(conn,plan="mini",model_id=NANO_BANANA_ID,now=observed)
    with pytest.raises(ValueError,match="PLAN_UNAVAILABLE"):
        quote_closed_nano25(conn,plan="business",now=observed)
    with pytest.raises(ValueError,match="CATALOG_STALE"):
        quote_closed_nano25(conn,plan="mini",now=observed + timedelta(hours=7))
    for fields, reason in (({"enabled":1},"POLZA_IMAGE_DISABLED"), ({"supplierCapRub":"2.89"},"ABOVE_CONFIGURED_PRICE")):
        conn.execute("UPDATE admin_settings SET value_json=? WHERE key=?", (json.dumps(draft | fields),key))
        with pytest.raises(ValueError,match=reason):
            quote_closed_nano25(conn,plan="mini",now=observed)
