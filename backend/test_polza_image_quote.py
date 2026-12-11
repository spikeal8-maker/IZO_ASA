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
