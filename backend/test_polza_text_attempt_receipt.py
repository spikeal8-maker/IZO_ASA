from contextlib import closing
from decimal import Decimal
import json
import subprocess
import sys

import pytest

from app.services.polza_text_attempt_fence import claim_polza_text_attempt
from app.services.polza_text_attempt_receipt import RECEIPT_FIELD, record_polza_text_attempt_receipt
from test_polza_text_attempt_fence import ARGS, NOW, _snapshot, reserved

PAYLOAD = {"id": "gen_fixture_123", "usage": {"cost_rub": Decimal("0.00012345"), "prompt_tokens": 10}}


def _record(connect, payload=PAYLOAD, **override):
    return record_polza_text_attempt_receipt(connect, provider_payload=payload, **{**ARGS, **override})


def test_keeps_private_exact_cost_and_id_after_process_restart_without_second_charge(reserved):
    assert claim_polza_text_attempt(reserved, **ARGS, now=NOW)
    with closing(reserved()) as db, db:
        db.execute("UPDATE phone_chat_requests SET state='failed'")
        path = db.execute("PRAGMA database_list").fetchone()[2]
    raw, ledger, bal = _snapshot(reserved)
    assert _record(reserved)
    changed, ledger_after, bal_after = _snapshot(reserved)
    assert changed.startswith(raw[:-1] + ",") and ledger_after == ledger and bal_after == bal
    assert _record(reserved)
    assert not _record(reserved, {"id": "gen_other", "usage": {"cost_rub": "2"}})
    assert _snapshot(reserved) == (changed, ledger, bal)
    script = ("import json,sqlite3,sys; c=sqlite3.connect(sys.argv[1]); "
              "r=c.execute('SELECT charge_json,response_json FROM phone_chat_requests').fetchone(); "
              "print(json.dumps([json.loads(r[0])[sys.argv[2]],r[1]])); c.close()")
    receipt, public_response = json.loads(subprocess.check_output([sys.executable, "-B", "-c", script, path, RECEIPT_FIELD]))
    assert receipt["providerRequestId"] == "gen_fixture_123" and receipt["actualCostRub"] == "0.00012345"
    assert receipt["status"] == "actual" and public_response is None


def test_unknown_stays_null_even_when_request_may_have_been_paid(reserved):
    assert claim_polza_text_attempt(reserved, **ARGS, now=NOW)
    assert _record(reserved, None)
    data = json.loads(_snapshot(reserved)[0])[RECEIPT_FIELD]
    assert data["status"] == "unknown" and data["actualCostRub"] is None and data["providerRequestId"] is None


@pytest.mark.parametrize("case", ["missing-fence", "different-owner", "different-fingerprint", "bad-marker", "bad-ledger"])
def test_cannot_write_into_unfenced_or_mismatched_attempt(reserved, case):
    if case != "missing-fence":
        assert claim_polza_text_attempt(reserved, **ARGS, now=NOW)
    if case == "bad-marker":
        with closing(reserved()) as db, db:
            data = json.loads(db.execute("SELECT charge_json FROM phone_chat_requests").fetchone()[0])
            data["polzaDispatchV1"] = "broken"
            db.execute("UPDATE phone_chat_requests SET charge_json=?", (json.dumps(data),))
    if case == "bad-ledger":
        with closing(reserved()) as db, db:
            db.execute("UPDATE token_ledger SET meta_json='{}'")
    before = _snapshot(reserved)
    overrides = {"user_id":"not-owner"} if case == "different-owner" else ({"fingerprint":"cd"*32} if case == "different-fingerprint" else {})
    assert not _record(reserved, **overrides)
    assert _snapshot(reserved) == before


def test_invalid_existing_receipt_is_not_an_identical_replay(reserved):
    assert claim_polza_text_attempt(reserved, **ARGS, now=NOW)
    payload = {"id": "gen_fixture_123", "usage": {"cost_rub": "0.025", "prompt_tokens": 1}}
    assert _record(reserved, payload)
    raw = json.loads(_snapshot(reserved)[0])
    raw[RECEIPT_FIELD]["promptTokens"] = True
    with closing(reserved()) as db, db:
        db.execute("UPDATE phone_chat_requests SET charge_json=?", (json.dumps(raw),))
    before = _snapshot(reserved)
    assert not _record(reserved, payload) and _snapshot(reserved) == before

