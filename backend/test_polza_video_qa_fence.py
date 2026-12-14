from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from uuid import uuid4

import pytest

from app.services import polza_video_qa as qa, polza_video_runtime as runtime
from app.services.polza_video_admission import claim_submit, remember_supplier_id
from app.services.polza_video_offer import ExactVideoQuote, SMOKE_SUPPLIER_CAP_RUB
from app.services.polza_video_studio import Request, Sale, Studio, VideoStudioError
from app.services.polza_video_settlement import _read

import main
from test_admin_analytics import temp_db

OWNER = "qa-synthetic-owner"
FOREIGN = "qa-synthetic-other"
QUOTE = Sale(ExactVideoQuote(Decimal("1.62"), SMOKE_SUPPLIER_CAP_RUB,"a"*64), Decimal("5"),13)
PROMPT = Request(qa.PROMPT)


def _owner_rows():
    with closing(main.db()) as c,c:
        for uid in (OWNER,FOREIGN):
            c.execute("INSERT INTO users(id,language,role,plan,token_balance,created_at,last_login_at) "
                      "VALUES (?,'ru','user','business',100,datetime('now'),datetime('now'))",(uid,))


def _env(monkeypatch, minutes=8):
    names = qa.NAMES
    for key, val in zip(names,(OWNER,"1"*32,(datetime.now(timezone.utc)+timedelta(minutes=minutes)).isoformat(),
                               QUOTE.public()["fingerprint"]), strict=True):
        monkeypatch.setenv(key,val)


def _studio(resolver):
    return Studio(main.db,resolver,lambda *_:None,main.charge_generation_tokens)


def _submit(studio, owner, req=PROMPT, key=None):
    return studio.submit(owner,req,key=key or "pzv-"+str(uuid4()),quote_id=QUOTE.public()["fingerprint"])


def test_owner_only_single_atomic_admission_and_exact_worker_allowlist(monkeypatch,temp_db):
    main.init_db()
    _owner_rows()
    for key in qa.NAMES: monkeypatch.delenv(key, raising=False)
    old=_submit(_studio(lambda *_: QUOTE),OWNER)["id"]
    monkeypatch.setenv(runtime.ENABLE,"1")
    monkeypatch.setenv(runtime.ENV,runtime.SOCKET)
    monkeypatch.setenv(runtime.SALES,"0")
    monkeypatch.setattr(runtime,"_ready_until",runtime.monotonic()+120)
    monkeypatch.setattr(runtime,"_socket_ready",lambda:True)
    monkeypatch.setattr(runtime,"local_sale",lambda *_a,**_k: QUOTE)
    _env(monkeypatch)
    studio=_studio(runtime.resolve_sale)
    assert studio.offer(OWNER)["fingerprint"]==QUOTE.public()["fingerprint"]
    with pytest.raises(VideoStudioError): studio.offer(FOREIGN)
    with pytest.raises(VideoStudioError): _submit(studio,OWNER,Request("wrong prompt"))
    with closing(main.db()) as conn:
        assert not qa.can_work(conn,qa.current()[1],old)
        assert conn.execute("SELECT count(*) FROM token_ledger").fetchone()[0]==1
    gate=Barrier(2)
    def try_submit(_):
        key="pzv-"+str(uuid4())
        gate.wait(timeout=3)
        try:
            return key,_submit(studio,OWNER,key=key)["id"]
        except VideoStudioError:
            return None
    with ThreadPoolExecutor(2) as pool:
        admitted=[x for x in pool.map(try_submit,range(2)) if x is not None]
    assert len(admitted)==1
    key,job=admitted[0]
    assert _submit(studio,OWNER,key=key)["id"]==job
    with pytest.raises(VideoStudioError): _submit(studio,OWNER)
    with pytest.raises(VideoStudioError): studio.offer(OWNER)
    with closing(main.db()) as conn:
        config=qa.current()[1]
        assert qa.can_work(conn,config,job)
        old_intent=_read(conn,OWNER,old).owned
        new_intent=_read(conn,OWNER,job).owned
        assert conn.execute("SELECT count(*) FROM token_ledger").fetchone()[0]==2
    with pytest.raises(ValueError,match="QA_JOB_NOT_AUTHORIZED"): claim_submit(main.db,old_intent)
    grant=claim_submit(main.db,new_intent)
    assert grant.action=="send" and claim_submit(main.db,new_intent).action=="hold"
    assert remember_supplier_id(main.db,new_intent,grant=grant.grant,supplier_id="gen_89870110")
    _env(monkeypatch,minutes=-1)
    with closing(main.db()) as conn:
        assert qa.can_work(conn,qa.current()[1],job)
        assert not qa.can_work(conn,qa.current()[1],old)
    assert claim_submit(main.db,new_intent).action=="poll"


def test_partial_or_expired_qa_config_does_not_fall_back_to_public_sales(monkeypatch,temp_db):
    main.init_db()
    _owner_rows()
    for name in qa.NAMES: monkeypatch.delenv(name,raising=False)
    monkeypatch.setenv(runtime.ENABLE,"1")
    monkeypatch.setenv(runtime.ENV,runtime.SOCKET)
    monkeypatch.setenv(runtime.SALES,"1")
    monkeypatch.setattr(runtime,"_ready_until",runtime.monotonic()+120)
    monkeypatch.setattr(runtime,"_socket_ready",lambda:True)
    monkeypatch.setattr(runtime,"local_sale",lambda *_a,**_k: QUOTE)
    studio=_studio(runtime.resolve_sale)
    assert studio.offer(FOREIGN)["model"]==QUOTE.public()["model"]
    monkeypatch.setenv(qa.NAMES[0],OWNER)
    assert qa.current()==(True,None)
    for who in (OWNER,FOREIGN):
        with pytest.raises(VideoStudioError): studio.offer(who)
    _env(monkeypatch,minutes=-1)
    with pytest.raises(VideoStudioError): _submit(studio,OWNER)
    with closing(main.db()) as conn:
        assert not conn.execute("SELECT 1 FROM jobs").fetchone()
        assert not conn.execute("SELECT 1 FROM token_ledger").fetchone()


def test_new_same_owner_job_expires_before_first_send(monkeypatch,temp_db):
    main.init_db()
    _owner_rows()
    _env(monkeypatch)
    job=_submit(_studio(lambda *_: QUOTE),OWNER)["id"]
    with closing(main.db()) as conn: checked=_read(conn,OWNER,job).owned
    _env(monkeypatch,minutes=-1)
    with pytest.raises(ValueError,match="QA_JOB_NOT_AUTHORIZED"): claim_submit(main.db,checked)
