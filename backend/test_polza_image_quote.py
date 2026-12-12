from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import sqlite3

import pytest

from app.services.polza_catalog import CATALOG_SETTINGS_KEY
from app.services.polza_image_quote import MODEL_ID, SETTINGS_KEY, quote_image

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
