"""File-backed SQLite proofs for Polza image dispatch, with no network."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
import sqlite3
from threading import Barrier

import pytest

from app.services import polza_image_dispatch as fence


@pytest.fixture
def admitted(tmp_path):
    path = tmp_path / "admission.sqlite"

    def connect():
        conn = sqlite3.connect(path, timeout=5)
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    with connect() as conn:
        conn.executescript("""
        CREATE TABLE users(id TEXT PRIMARY KEY);
        CREATE TABLE jobs(id TEXT PRIMARY KEY,user_id TEXT,provider TEXT,mode TEXT,status TEXT);
        CREATE TABLE generation_admissions(job_id TEXT PRIMARY KEY,user_id TEXT,request_fingerprint TEXT);
        CREATE TABLE generation_refunds(job_id TEXT PRIMARY KEY);
        CREATE TABLE token_ledger(id TEXT PRIMARY KEY,user_id TEXT,delta INT,reason TEXT,meta_json TEXT);
        INSERT INTO users VALUES ('u1'),('u2');
        INSERT INTO jobs VALUES ('j1','u1','polza','text_to_image','queued');
        """)
        conn.execute("INSERT INTO generation_admissions VALUES ('j1','u1',?)", ("a" * 64,))
        billing = {"provider": "polza", "model_id": fence.MODEL_ID, "quote_rub": "1.25", "currency": "RUB", "unit": "image"}
        receipt = {"jobId": "j1", "provider": "polza", "daily_part": 0, "balance_part": 3, "billing": billing}
        conn.execute("INSERT INTO token_ledger VALUES ('l1','u1',-3,'generation',?)", (json.dumps(receipt),))
    params = dict(job_id="j1",user_id="u1",fingerprint="a"*64,ledger_id="l1",model_id=fence.MODEL_ID,quote_rub=Decimal("1.25"))
    return connect, params


def test_two_writers_only_one_can_submit_then_reentry_polls_same_id(admitted):
    conn, p = admitted
    start = Barrier(2)

    def contender():
        start.wait(timeout=4)
        return fence.claim(conn, **p)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = [f.result(timeout=7) for f in [pool.submit(contender), pool.submit(contender)]]
    assert sorted(x.action for x in (a, b)) == ["hold", "send"]
    permit = next(x for x in (a, b) if x.action == "send")
    assert permit.token and not fence.remember_supplier_id(conn,job_id="j1",user_id="u1",ledger_id="l1",token="bad",supplier_id="aig_x")
    assert fence.remember_supplier_id(conn,job_id="j1",user_id="u1",ledger_id="l1",token=permit.token,supplier_id="aig_x")
    assert not fence.remember_supplier_id(conn,job_id="j1",user_id="u1",ledger_id="l1",token=permit.token,supplier_id="aig_y")
    assert fence.claim(conn, **p) == fence.Dispatch("poll", supplier_id="aig_x")


def test_unknown_stays_on_hold_even_across_connections(admitted):
    conn, p = admitted
    permit=fence.claim(conn,**p)
    assert fence.mark_unknown(conn,job_id="j1",user_id="u1",ledger_id="l1",token=permit.token)
    assert not fence.remember_supplier_id(conn,job_id="j1",user_id="u1",ledger_id="l1",token=permit.token,supplier_id="aig_x")
    assert fence.claim(conn,**p).action=="hold"
    with conn() as c:

        assert c.execute("SELECT COUNT(*) FROM generation_refunds").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM token_ledger").fetchone()[0] == 1


@pytest.mark.parametrize("changes", [dict(user_id="u2"), dict(fingerprint="b"*64), dict(ledger_id="wrong"), dict(quote_rub=Decimal("2"))])
def test_wrong_owner_fingerprint_ledger_or_quote_cannot_dispatch(admitted,changes):
    conn,p=admitted
    with pytest.raises(ValueError,match="RESERVATION_MISMATCH"):
        fence.claim(conn,**(p|changes))
    assert fence.claim(conn,**p).action=="send"


def test_dispatch_binds_explicit_model_to_the_persisted_charge(admitted):
    conn, p = admitted
    with pytest.raises(ValueError, match="RESERVATION_MISMATCH"):
        fence.claim(conn, **(p | {"model_id": fence.NANO_BANANA_ID}))
    with conn() as c:
        c.execute("UPDATE token_ledger SET meta_json=json_set(meta_json,'$.billing.model_id',?) WHERE id='l1'",
                  (fence.NANO_BANANA_ID,))
    with pytest.raises(ValueError, match="RESERVATION_MISMATCH"):
        fence.claim(conn, **p)
    assert fence.claim(conn, **(p | {"model_id": fence.NANO_BANANA_ID})).action == "send"
    assert fence.claim(conn, **(p | {"model_id": fence.NANO_BANANA_ID})).action == "hold"


def test_reconciliation_without_cost_is_not_free_and_second_receipt_is_not_applied(admitted):
    conn,p=admitted
    token=fence.claim(conn,**p).token
    assert fence.remember_supplier_id(conn,job_id="j1",user_id="u1",ledger_id="l1",token=token,supplier_id="aig_p")
    assert not fence.record_terminal(conn,job_id="j1",user_id="u1",ledger_id="l1",supplier_id="aig_wrong",state="completed",actual_rub=None)
    assert fence.record_terminal(conn,job_id="j1",user_id="u1",ledger_id="l1",supplier_id="aig_p",state="completed",actual_rub=None)
    assert not fence.record_terminal(conn,job_id="j1",user_id="u1",ledger_id="l1",supplier_id="aig_p",state="completed",actual_rub=None)
    assert fence.claim(conn,**p) == fence.Dispatch("completed",supplier_id="aig_p",actual_rub=None)
    with pytest.raises(ValueError,match="RECEIPT_CONFLICT"):
        fence.record_terminal(conn,job_id="j1",user_id="u1",ledger_id="l1",supplier_id="aig_p",state="completed",actual_rub=Decimal("0"))


def test_lookup_uses_actual_generation_ledger_and_disallows_refunded_job(admitted):
    conn,p=admitted
    with conn() as c:
        assert fence.ledger_for_job(c,job_id="j1",user_id="u1")=="l1"
        c.execute("INSERT INTO generation_refunds VALUES ('j1')")
    with pytest.raises(ValueError,match="RESERVATION_MISMATCH"):
        fence.claim(conn,**p)
