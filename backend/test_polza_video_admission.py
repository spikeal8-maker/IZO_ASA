from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
import json
import sqlite3

import pytest

from app.services.generation_admission import IdempotencyConflict, admit_generation
from app.services.polza_video_admission import MARKER, OwnedVideo, claim_submit, remember_supplier_id


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "video-fixture.sqlite"

    def connect():
        return sqlite3.connect(path, timeout=5)

    with connect() as db:
        db.executescript("""
        CREATE TABLE jobs(id TEXT PRIMARY KEY,user_id TEXT,status TEXT,provider TEXT,mode TEXT);
        CREATE TABLE generation_admissions(user_id TEXT,idempotency_key TEXT,request_fingerprint TEXT,
          job_id TEXT,response_json TEXT,created_at TEXT,PRIMARY KEY(user_id,idempotency_key));
        CREATE TABLE token_ledger(id TEXT PRIMARY KEY,user_id TEXT,delta INTEGER,reason TEXT,meta_json TEXT);
        CREATE TABLE generation_refunds(job_id TEXT PRIMARY KEY);
        """)
    return connect


def _admit(connect, *, user="u1", key="visible-key", prompt="sky", provider="polza", mode="text_to_video"):
    request = {"provider": provider, "mode": mode, "model": "polza:fixture/video", "prompt": prompt, "duration": 4}

    def create(db):
        job = "job-" + user
        db.execute("INSERT INTO jobs VALUES (?,?,'queued',?,?)", (job, user, provider, mode))
        meta = {"jobId": job,"provider": "polza","daily_part":0,"balance_part":9,
                "billing":{"provider":"polza","currency":"RUB","unit":"video","model_id":"polza:fixture/video","quote_rub":"3"}}
        db.execute("INSERT INTO token_ledger VALUES (?,?,-9,'generation',?)", ("ledger-"+user, user, json.dumps(meta)))
        return job, {"id": job, "status": "queued"}

    with connect() as db:
        result = admit_generation(db, trusted_user_id=user, idempotency_key=key,
                                  normalized_request=request, create_job_and_accounting=create)
    return result, OwnedVideo(result.job_id, user, result.request_fingerprint, "polza:fixture/video", Decimal("3.00"), 9)


def test_lost_reply_reuses_job_debit_and_never_resubmits_after_restart(database):
    first, owned = _admit(database)
    grant = claim_submit(database, owned)
    assert first.created and grant.action == "send" and grant.grant
    # Worker loses the supplier response. All later calls use fresh connections.
    retry, same = _admit(database)
    assert not retry.created and retry.response == first.response and same == owned
    for _ in range(3):
        held = claim_submit(database, same)
        assert held.action == "hold" and held.grant is None
    with database() as db:
        assert db.execute("SELECT COUNT(*),SUM(delta) FROM token_ledger").fetchone() == (1, -9)
        assert db.execute("SELECT COUNT(*) FROM generation_refunds").fetchone() == (0,)


def test_verified_supplier_id_persists_and_only_polls(database):
    _, owned = _admit(database)
    grant = claim_submit(database, owned).grant
    assert not remember_supplier_id(database, owned, grant="f"*32, supplier_id="fixture_remote_1")
    with pytest.raises(ValueError, match="SUPPLIER_ID"):
        remember_supplier_id(database, owned, grant=grant, supplier_id="https://untrusted.invalid")
    assert remember_supplier_id(database, owned, grant=grant, supplier_id="fixture_remote_1")
    assert not remember_supplier_id(database, owned, grant=grant, supplier_id="fixture_other")
    result = claim_submit(database, owned)
    assert (result.action,result.grant,result.supplier_id) == ("poll",None,"fixture_remote_1")


def test_same_user_changed_request_conflicts_but_key_has_separate_owner_scope(database):
    _, owned = _admit(database)
    with pytest.raises(IdempotencyConflict):
        _admit(database, prompt="different")
    _, other = _admit(database, user="u2")
    assert other.job_id != owned.job_id
    with pytest.raises(ValueError, match="MISMATCH"):
        claim_submit(database, replace(owned,user_id="u2"))


@pytest.mark.parametrize(("provider","mode"), [("openrouter","text_to_video"),("polza","text_to_image"),("polza","image_to_video")])
def test_forbid_other_provider_or_mode(database, provider, mode):
    _, owned = _admit(database,provider=provider,mode=mode)
    with pytest.raises(ValueError, match="MISMATCH"):
        claim_submit(database, owned)


@pytest.mark.parametrize("adjustment", [{"model_id":"polza:fixture/other"},{"clip_quote_rub":Decimal("3.01")},
                                        {"credits":8},{"request_fingerprint":"e"*64}])
def test_require_exact_model_price_balance_and_fingerprint(database, adjustment):
    _, owned = _admit(database)
    with pytest.raises(ValueError, match="MISMATCH"):
        claim_submit(database, replace(owned, **adjustment))
    assert claim_submit(database, owned).action == "send"


def test_reject_refund_or_duplicate_debit(database):
    _, owned = _admit(database)
    with database() as db:
        db.execute("INSERT INTO generation_refunds VALUES (?)",(owned.job_id,))
    with pytest.raises(ValueError, match="MISMATCH"):
        claim_submit(database,owned)
    with database() as db:
        db.execute("DELETE FROM generation_refunds")
        db.execute("INSERT INTO token_ledger SELECT 'second',user_id,delta,reason,meta_json FROM token_ledger")
    with pytest.raises(ValueError, match="MISMATCH"):
        claim_submit(database,owned)


def test_two_workers_only_one_persistent_grant(database):
    _, owned = _admit(database)
    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(lambda _: claim_submit(database, owned), range(2)))
    assert sorted(x.action for x in outcomes) == ["hold","send"]
    assert sum(x.grant is not None for x in outcomes) == 1
    with database() as db:
        meta = json.loads(db.execute("SELECT meta_json FROM token_ledger").fetchone()[0])
        assert meta[MARKER]["request_fingerprint"] == owned.request_fingerprint
