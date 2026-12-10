from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest

from app.database import PHONE_CHAT_REQUEST_LIFECYCLE_SCHEMA_SQL
from app.services.chat_request_lifecycle import ChatRequestLifecycle
from app.services.polza_text_attempt_fence import MARKER_KEY, claim_polza_text_attempt

NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
ARGS = dict(user_id="user-1", request_id="req-1", fingerprint="ab"*32, public_model_id="polza:test/model")


@pytest.fixture
def reserved(tmp_path):
    path = tmp_path / "chat.sqlite"
    def connect():
        db = sqlite3.connect(path, timeout=5)
        db.row_factory = sqlite3.Row
        return db
    with closing(connect()) as db, db:
        db.executescript(
            "CREATE TABLE users (id TEXT PRIMARY KEY,internal_user_id TEXT,plan TEXT NOT NULL DEFAULT 'mini',"
            "role TEXT NOT NULL DEFAULT 'user',token_balance INTEGER NOT NULL,daily_tokens_used INTEGER NOT NULL DEFAULT 0,"
            "last_daily_reset TEXT,tokens_used INTEGER NOT NULL DEFAULT 0,last_seen_at TEXT);"
            "CREATE TABLE token_ledger(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,delta INTEGER NOT NULL,reason TEXT NOT NULL,"
            "meta_json TEXT NOT NULL,created_at TEXT NOT NULL);"
            + PHONE_CHAT_REQUEST_LIFECYCLE_SCHEMA_SQL
        )
        db.execute("INSERT INTO users (id,token_balance) VALUES ('user-1',100)")
    life = ChatRequestLifecycle(connect=connect, get_tariffs=lambda _: {"mini":{"daily_tokens":25}},
                                reconcile_tariff=lambda *args, **kw: None, clock=lambda: NOW)
    assert life.begin(user_id=ARGS["user_id"], request_id=ARGS["request_id"], fingerprint=ARGS["fingerprint"],
                      provider="polza", model=ARGS["public_model_id"], token_cost=0.1)["state"] == "started"
    return connect


def _snapshot(connect):
    with closing(connect()) as db:
        return (db.execute("SELECT charge_json FROM phone_chat_requests").fetchone()[0],
                [tuple(r) for r in db.execute("SELECT * FROM token_ledger")],
                db.execute("SELECT token_balance FROM users").fetchone()[0])


def test_real_reservation_two_connections_and_restart_only_allow_one_attempt(reserved):
    charge, ledger, bal = _snapshot(reserved)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: claim_polza_text_attempt(reserved, **ARGS, now=NOW), range(2))) == [False, True]
    output, after_ledger, after_bal = _snapshot(reserved)
    assert output[:len(charge)-1] == charge[:-1]
    result = json.loads(output)
    assert result.pop(MARKER_KEY) == NOW.isoformat() and result == json.loads(charge)
    assert after_ledger == ledger and after_bal == bal
    assert not claim_polza_text_attempt(reserved, **ARGS, now=NOW)
    assert _snapshot(reserved) == (output, ledger, bal)


@pytest.mark.parametrize("changes", [
    {"user_id":"different"}, {"request_id":"other"}, {"public_model_id":"polza:test/other"},
    {"fingerprint":"cd"*32}, {"fingerprint":"AB"*32}, {"now":NOW.replace(tzinfo=None)},
    {"now":NOW+timedelta(minutes=5)},
])
def test_mismatched_or_expired_attempt_writes_nothing(reserved, changes):
    before = _snapshot(reserved)
    assert not claim_polza_text_attempt(reserved, **{**ARGS, "now":NOW, **changes})
    assert _snapshot(reserved) == before


@pytest.mark.parametrize(("query", "params"), [
    ("DELETE FROM token_ledger", ()),
    ("UPDATE token_ledger SET user_id='other'", ()),
    ("UPDATE token_ledger SET reason='free_chat'", ()),
    ("UPDATE token_ledger SET meta_json='{}'", ()),
    ("UPDATE phone_chat_requests SET provider='openrouter'", ()),
    ("UPDATE phone_chat_requests SET state='failed'", ()),
    ("UPDATE phone_chat_requests SET charged_ledger_id='not-found'", ()),
    ("UPDATE phone_chat_requests SET charge_json=?", ('{"ledger_id":"a","ledger_id":"b"}',)),
    ("UPDATE phone_chat_requests SET charge_json=?", ('{"x":NaN}',)),
    ("UPDATE phone_chat_requests SET lease_expires_at='broken'", ()),
])
def test_denies_corrupt_or_unreserved_row_without_any_write(reserved, query, params):
    with closing(reserved()) as db, db:
        db.execute(query, params)
    before = _snapshot(reserved)
    assert not claim_polza_text_attempt(reserved, **ARGS, now=NOW)
    assert _snapshot(reserved) == before

