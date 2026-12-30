"""Native cost observation stays durable before artifact settlement; no billing change."""
from asyncio import run
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import json
from uuid import uuid4

import pytest

import main
from app.integrations.polza_video_uds import VerifiedArtifact
from app.integrations.polza_video_wire import MediaContractError, VideoStatus
from app.services.polza_video_admission import MARKER, claim_submit, remember_supplier_id
from app.services.polza_video_offer import ExactVideoQuote, SMOKE_SUPPLIER_CAP_RUB
from app.services.polza_video_settlement import NATIVE, RECEIPT, _read, _settle, tick
from app.services.polza_video_studio import Request, Sale, Studio
from test_admin_analytics import temp_db

OWNER = "observation-owner"
SID = "gen_88000001"
CLIP = Decimal("1.62")
ARTIFACT = VerifiedArtifact(100, "b" * 64)

def _sale():
    return Sale(ExactVideoQuote(CLIP, SMOKE_SUPPLIER_CAP_RUB, "a" * 64), Decimal("5"), 7)


@pytest.fixture
def admitted(temp_db):
    stamp = datetime.now(timezone.utc).isoformat()
    with closing(main.db()) as c, c:
        c.execute("INSERT INTO users (id,language,role,plan,token_balance,created_at,last_login_at) "
                  "VALUES (?,?,?,?,?,?,?)", (OWNER, "ru", "user", "business", 100, stamp, stamp))
    studio = Studio(main.db, lambda *_: _sale(), lambda *_: None, main.charge_generation_tokens)
    job = studio.submit(OWNER, Request("blue ocean"), key=f"pzv-{uuid4()}",
                        quote_id=_sale().public()["fingerprint"])["id"]
    with main.db() as conn:
        saved = _read(conn, OWNER, job)
    permit = claim_submit(main.db, saved.owned)
    assert remember_supplier_id(main.db, saved.owned, grant=permit.grant, supplier_id=SID)
    return job

class Media:
    def __init__(self, status, *, store_error=None):
        self.status, self.store_error, self.stores = status, store_error, 0

    async def ready(self):
        return True

    async def poll(self, media_id):
        return self.status

    async def submit(self, prompt, *, cap):
        pytest.fail("dispatch is not expected for an already dispatched job")

    async def store(self, status, quote, target):
        self.stores += 1
        if self.store_error is not None:
            raise self.store_error
        return ARTIFACT

def _status(cost, supplier=SID):
    return VideoStatus(supplier, "completed", cost, "https://s3.polza.ai/f/fixture/out.mp4")

def _raw(job):
    with main.db() as conn:
        return conn.execute("SELECT meta_json FROM token_ledger WHERE json_extract(meta_json,'$.jobId')=?",
                            (job,)).fetchone()[0]

def _meta(job):
    return json.loads(_raw(job))

def _tick(job, media, tmp_path):
    return run(tick(main.db, OWNER, job, media=media, directory=tmp_path, evict=lambda *_: None))

@pytest.mark.parametrize(("cost", "store_error", "result"), [
    ("2.50", None, "receipt_review"),
    ("1.62", "VIDEO_ARTIFACT_UNAVAILABLE", "awaiting_artifact"),
])
def test_hold_retains_exact_observation_and_same_debit(admitted, tmp_path, cost, store_error, result):
    media=Media(_status(Decimal(cost)),store_error=MediaContractError(store_error) if store_error else None)
    assert _tick(admitted,media,tmp_path) == result
    old=_raw(admitted)
    mark=json.loads(old)[NATIVE]
    assert mark["supplier_id"] == SID and Decimal(mark["cost_rub"]) == Decimal(cost)
    assert media.stores == (1 if store_error else 0)
    assert _tick(admitted,media,tmp_path) == result and _raw(admitted) == old
    with main.db() as conn:
        assert conn.execute("SELECT status FROM jobs WHERE id=?", (admitted,)).fetchone()[0] == "queued"
        assert conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == 0
        assert conn.execute("SELECT token_balance FROM users WHERE id=?", (OWNER,)).fetchone()[0] == 93
        assert conn.execute("SELECT delta FROM token_ledger WHERE json_extract(meta_json,'$.jobId')=?",(admitted,)).fetchone()[0] == -7


@pytest.mark.parametrize(("cost", "supplier"), [("1.61",SID), ("1.62","gen_88000002")])
def test_conflicting_native_evidence_never_overwrites_or_delivers(admitted,tmp_path,cost,supplier):
    held=Media(_status(CLIP),store_error=MediaContractError("VIDEO_ARTIFACT_UNAVAILABLE"))
    assert _tick(admitted,held,tmp_path) == "awaiting_artifact"
    before=_raw(admitted)
    bad=Media(_status(Decimal(cost),supplier))
    with pytest.raises(ValueError,match="VIDEO_NATIVE_RECEIPT_CONFLICT"):
        _tick(admitted,bad,tmp_path)
    assert bad.stores == 0 and _raw(admitted) == before


def test_invalid_amount_never_delivers(admitted,tmp_path):
    media=Media(_status(Decimal("1.000000001")))
    assert _tick(admitted,media,tmp_path) == "receipt_review"
    assert media.stores == 0 and NATIVE not in _meta(admitted)


def test_normal_settlement_preserves_both_receipts(admitted,tmp_path):
    assert _tick(admitted,Media(_status(CLIP)),tmp_path) == "completed"
    meta=_meta(admitted)
    assert meta[NATIVE]["cost_rub"] == meta[RECEIPT]["cost_rub"] == "1.62"
    assert meta[MARKER]["supplier_id"] == SID
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM videos WHERE job_id=?", (admitted,)).fetchone()[0] == 1
        assert conn.execute("SELECT token_balance FROM users WHERE id=?", (OWNER,)).fetchone()[0] == 93


def test_historical_completed_job_is_not_backfilled(admitted,tmp_path):
    with main.db() as conn:
        saved=_read(conn,OWNER,admitted)
    assert _settle(main.db,saved,SID,CLIP,tmp_path/(admitted+".mp4"),ARTIFACT,lambda *_:None) == "completed"
    before=_raw(admitted)
    assert _tick(admitted,Media(_status(CLIP)),tmp_path) == "completed"
    assert NATIVE not in _meta(admitted) and _raw(admitted) == before
