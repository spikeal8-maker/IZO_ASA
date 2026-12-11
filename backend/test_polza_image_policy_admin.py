from datetime import datetime, timezone
import json
import sqlite3

import pytest

from app.services import polza_image_quote as quotes
from app.services.polza_catalog import CATALOG_SETTINGS_KEY

from app.services import polza_image_policy_admin as admin


def database():
    conn=sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE admin_settings(key TEXT PRIMARY KEY,value_json TEXT,updated_at TEXT)")
    conn.commit()
    return conn


def clock(): return datetime.now(timezone.utc).isoformat()


def catalog(conn,supplier):
    row={"id":quotes.MODEL_ID,"provider":"polza","upstreamId":"bytedance/seedream-4","modelType":"image",
          "currency":"RUB","pricingConditional":False,"quotedUnits":[{"unit":"per_request","amount":supplier}]}
    snap={"revision":1,"fetchedAt":clock(),"lastError":None,"rows":[row]}
    conn.execute("INSERT INTO admin_settings VALUES (?,?,?)",(CATALOG_SETTINGS_KEY,json.dumps(snap),clock()))
    conn.commit()


def set_policy(conn,policy,audit,rev=None):
    if not conn.in_transaction: conn.execute("BEGIN IMMEDIATE")
    return admin.save_policy(conn,{"revision":rev or admin.read_policy(conn)["revision"],"policy":policy},now_iso=clock(),audit=audit)


VALID={"enabled":True,"plans":["plus"],"retailRub":"4.01","creditRub":"0.5","supplierCapRub":"3.00"}


def test_default_and_live_quote():
    conn=database()
    assert admin.read_policy(conn)["policy"]["enabled"] is False
    catalog(conn,"3.00")
    audit=[]
    result=set_policy(conn,VALID,audit.append)
    conn.commit()
    assert audit==[result["policy"]]
    assert quotes.quote_image(conn,plan="plus").tokens==9


def test_stale_revision_and_missing_price_cannot_publish():
    conn=database()
    rev=admin.read_policy(conn)["revision"]
    audit=[]
    with pytest.raises(admin.ImagePolicyError):
        set_policy(conn,VALID,audit.append,rev)
    assert admin.read_policy(conn)["revision"]==rev and not audit
    conn.rollback(); catalog(conn,"3.50")
    with pytest.raises(admin.ImagePolicyError):
        set_policy(conn,VALID,audit.append,rev)
    assert admin.read_policy(conn)["revision"]==rev and not audit
    conn.rollback()
    draft=set_policy(conn,VALID|{"enabled":False},audit.append,rev)
    conn.commit()
    with pytest.raises(admin.ImagePolicyError,match="STALE"):
        set_policy(conn,VALID,audit.append,rev)
    assert admin.read_policy(conn)["revision"]==draft["revision"]


def test_audit_error_rolls_back_policy_and_user_can_disable():
    conn=database(); catalog(conn,"3.00"); audit=[]
    live=set_policy(conn,VALID,audit.append)
    conn.commit()
    def fail(_): raise RuntimeError("synthetic audit failure")
    with pytest.raises(RuntimeError,match="audit"):
        set_policy(conn,VALID|{"enabled":False},fail)
    assert admin.read_policy(conn)==live
    conn.rollback()
    off=set_policy(conn,live["policy"]|{"enabled":False},audit.append)
    conn.commit()
    assert not off["policy"]["enabled"]
    with pytest.raises(ValueError,match="DISABLED"):
        quotes.quote_image(conn,plan="plus")


@pytest.mark.parametrize("bad",[{"plans":["plus","plus"]},{"plans":["admin"]},{"creditRub":"0"},
                                {"creditRub":"NaN"},{"retailRub":"2"},{"supplierCapRub":"4.02"},{"enabled":1}])
def test_malformed_price_or_plan_inactive(bad):
    conn=database()
    with pytest.raises(admin.ImagePolicyError): set_policy(conn,VALID|bad,lambda _:None)
    assert not admin.read_policy(conn)["policy"]["enabled"]


def test_catalog_timestamp_and_price_limit_boundaries():
    from datetime import timedelta

    conn = database()
    catalog(conn, "3.00000000")
    observed = datetime.fromisoformat(quotes.supplier_image_quote(conn)[2])
    policy = VALID | {"retailRub": "3.0000", "supplierCapRub": "3"}
    set_policy(conn, policy, lambda _: None)
    conn.commit()
    assert quotes.quote_image(conn, plan="plus", now=observed + quotes.MAX_AGE).tokens == 6
    for when in (observed - timedelta(microseconds=1), observed + quotes.MAX_AGE + timedelta(microseconds=1)):
        with pytest.raises(ValueError, match="CATALOG_STALE"):
            quotes.quote_image(conn, plan="plus", now=when)


def test_failed_audit_rolls_back_both_rows_in_savepoint():
    conn = database()
    catalog(conn, "3")
    conn.execute("CREATE TABLE fixture_audit(note TEXT)")
    def partially_written_audit(_):
        conn.execute("INSERT INTO fixture_audit VALUES ('partial')")
        raise RuntimeError("write failed")

    with pytest.raises(RuntimeError, match="write failed"):
        set_policy(conn, VALID, partially_written_audit)
    assert conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM fixture_audit").fetchone() == (0,)
    assert admin.read_policy(conn)["policy"]["enabled"] is False
