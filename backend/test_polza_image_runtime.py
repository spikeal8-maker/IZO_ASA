import asyncio
from decimal import Decimal
import io
import json

from PIL import Image
import pytest

from app.integrations.polza import PolzaTransportError
from app.integrations.polza_media import PolzaImageStatus
from app.services.polza_image_runtime import advance
from test_polza_image_dispatch import admitted


def png(size=(32, 32)):
    buf = io.BytesIO()
    Image.new("RGB", size, "green").save(buf, "PNG")
    return buf.getvalue()


class Fake:
    def __init__(self, *, cost=Decimal("1.11"), fail=False, bad=False, wrong=False, nonsquare=False):
        self.calls = []
        self.cost, self.fail, self.bad, self.wrong = cost, fail, bad, wrong
        self.enabled = True
        self.nonsquare = nonsquare

    async def ready(self):
        return self.enabled

    async def submit(self, prompt):
        self.calls.append(("POST", prompt))
        if self.fail:
            raise PolzaTransportError("timeout", status_code=504)
        return PolzaImageStatus("gen_9876543210123456789", "pending", None, None)

    async def status(self, sid):
        self.calls.append(("GET", sid))
        return PolzaImageStatus("aig_wrong" if self.wrong else sid, "completed", None, self.cost)

    async def download(self, sid):
        self.calls.append(("GET artifact", sid))
        return b"<svg/>" if self.bad else png((32, 24) if self.nonsquare else (32, 32))


@pytest.fixture
def job(admitted, tmp_path):
    connect, _ = admitted
    with connect() as db:
        db.execute("UPDATE jobs SET id='job_1' WHERE id='j1'")
        db.execute("UPDATE generation_admissions SET job_id='job_1' WHERE job_id='j1'")
        db.execute("UPDATE token_ledger SET meta_json=json_set(meta_json,'$.jobId','job_1') WHERE id='l1'")

    def save(image, stem):
        path = tmp_path / (stem + ".png")
        image.save(path)
        return path

    def thumbnail(path):
        thumb = path.with_suffix(".thumb.png")
        with Image.open(path) as image:
            image.thumbnail((8, 8))
            image.save(thumb)
        return thumb

    def step(transport, owner="u1"):
        return asyncio.run(advance(connect, job_id="job_1", user_id=owner, prompt="Green",
                                   transport=transport, save_original=save, create_thumbnail=thumbnail))

    return step, connect


def test_nano_worker_uses_persisted_model_through_resume_and_receipt(job, monkeypatch, tmp_path):
    from app.services import polza_image_runtime as runtime
    from app.services.polza_image_quote import NANO_BANANA_ID
    from app.integrations.polza_media import NANO_BANANA_MODEL
    from app.services.polza_image_dispatch import MARKER

    _, connect = job
    with connect() as db:
        db.execute("""UPDATE token_ledger
            SET meta_json=json_set(meta_json,'$.billing.model_id',?,'$.billing.quote_rub','2.9')
            WHERE id='l1'""", (NANO_BANANA_ID,))
    routes = []
    first, resumed = Fake(cost=Decimal("2.90")), Fake(cost=Decimal("2.90"))
    fixtures = iter((first, resumed))

    def build_transport(*, api_key, model):
        routes.append(model)
        return next(fixtures)

    def save(image, stem):
        path = tmp_path / (stem + ".png")
        image.save(path)
        return path

    def thumbnail(path):
        thumb = path.with_suffix(".thumb.png")
        with Image.open(path) as image:
            image.thumbnail((8, 8))
            image.save(thumb)
        return thumb

    monkeypatch.setattr(runtime, "PolzaImagePrivateTransport", build_transport)
    def step():
        return asyncio.run(runtime.advance_from_app(connect, lambda: "fixture_only", save, thumbnail,
                                                    "job_1", "u1", "Green"))

    assert step().status == "awaiting_provider"
    done = step()
    assert done.status == "ready" and done.cost_rub == Decimal("2.90")
    assert done.files.image_path.name == "job_1_polza.png"
    assert routes == [NANO_BANANA_MODEL, NANO_BANANA_MODEL]
    assert first.calls == [("POST", "Green")]
    assert resumed.calls == [("GET", "gen_9876543210123456789"), ("GET artifact", "gen_9876543210123456789")]
    with connect() as db:
        assert db.execute("SELECT COUNT(*) FROM token_ledger").fetchone() == (1,)
        record = json.loads(db.execute("SELECT meta_json FROM token_ledger WHERE id='l1'").fetchone()[0])
    assert record["billing"]["model_id"] == NANO_BANANA_ID
    assert record[MARKER]["actual_rub"] == "2.9"


def test_restarted_worker_uses_stored_supplier_id_then_writes_owned_image(job):
    step, connect = job
    first = Fake()
    assert step(first).status == "awaiting_provider"
    assert first.calls == [("POST", "Green")]
    restarted = Fake()
    result = step(restarted)
    assert restarted.calls == [("GET", "gen_9876543210123456789"), ("GET artifact", "gen_9876543210123456789")]
    assert result.status == "ready" and result.cost_rub == Decimal("1.11")
    assert result.files.image_path.name == "job_1_polza.png"
    assert result.files.thumbnail_path.is_file()
    assert (result.files.width, result.files.height) == (32, 32)
    with connect() as db:
        assert db.execute("SELECT COUNT(*) FROM token_ledger").fetchone()[0] == 1
        meta = db.execute("SELECT meta_json FROM token_ledger").fetchone()[0]
        assert json.loads(meta)["polzaImageDispatchV1"]["actual_rub"] == "1.11"


def test_ambiguous_submit_is_never_replayed_or_refunded(job):
    step, connect = job
    first = Fake(fail=True)
    assert step(first).status == "hold"
    restarted = Fake()
    assert step(restarted).status == "hold" and not restarted.calls
    with connect() as db:
        assert db.execute("SELECT COUNT(*) FROM generation_refunds").fetchone()[0] == 0
        meta = db.execute("SELECT meta_json FROM token_ledger").fetchone()[0]
        mark = json.loads(meta)["polzaImageDispatchV1"]
        assert mark["submitEvidence"] == {"httpStatus": 504} and mark.get("supplier_id") is None


@pytest.mark.parametrize("kwargs,outcome,artifact", [
    ({"cost": None}, "receipt_review", False),
    ({"cost": Decimal("1.26")}, "receipt_review", False),
    ({"bad": True}, "awaiting_artifact", True),
    ({"nonsquare": True}, "awaiting_artifact", True),
    ({"wrong": True}, "hold", False),
])
def test_bad_receipt_or_artifact_is_not_ready(job, kwargs, outcome, artifact):
    step, _ = job
    fake = Fake(**kwargs)
    assert step(fake).status == "awaiting_provider"
    result = step(fake)
    assert result.status == outcome and result.files is None
    assert (("GET artifact", "gen_9876543210123456789") in fake.calls) == artifact
    assert fake.calls.count(("POST", "Green")) == 1


def test_wrong_owner_never_gets_a_provider_attempt(job):
    step, _ = job
    fake = Fake()
    with pytest.raises(ValueError, match="RESERVATION_MISMATCH"):
        step(fake, "u2")
    assert not fake.calls


@pytest.mark.parametrize("admin_session,plan", [(False, "plus"), (True, "free"), (False, "free")],
                         ids=["customer", "admin-on-free", "free-customer"])
def test_application_quote_admission_restart_and_gallery(monkeypatch, admin_session, plan):
    from datetime import datetime, timezone
    import stat
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    import main
    from app.services import polza_image_runtime as media
    from test_polza_image_quote import BASE_MODEL, BASE_POLICY, CATALOG_SETTINGS_KEY, MODEL_ID, SETTINGS_KEY

    main.init_db()
    snap = {"revision": 4, "lastError": None, "fetchedAt": datetime.now(timezone.utc).isoformat(), "rows": [BASE_MODEL]}
    with main.db() as conn:
        conn.execute("INSERT INTO users (id,plan,language,role,token_balance,created_at,last_login_at) VALUES ('owner','plus','ru','user',100,datetime('now'),datetime('now'))")
        conn.execute("INSERT INTO admin_settings (key,value_json,updated_at) VALUES (?,?,datetime('now'))", (SETTINGS_KEY,json.dumps(BASE_POLICY)))
        conn.execute("INSERT INTO admin_settings (key,value_json,updated_at) VALUES (?,?,datetime('now'))", (CATALOG_SETTINGS_KEY,json.dumps(snap)))
        conn.execute("UPDATE users SET plan=?, role=? WHERE id='owner'", (plan, "admin" if admin_session else "user"))

    trusted = {"legacy_user_id": "owner", "internal_user_id": "owner", "platform": "web"}
    monkeypatch.setattr(main, "resolve_trusted_user", lambda _request: trusted)
    monkeypatch.setattr(main, "require_generation_social_verification", lambda *args: None)
    monkeypatch.setattr(main, "expire_paid_plan_if_needed", lambda *_: None)
    monkeypatch.setattr(main, "ensure_rate_limit", lambda *_: None)
    monkeypatch.setattr(main, "record_event_log", lambda *a, **k: None)
    monkeypatch.setattr(main, "get_tariff_config",
                        lambda *_: {name: {"allowed_resolutions": main.DEFAULT_TARIFFS[name]["allowed_resolutions"], "daily_tokens": 400,
                                          "gallery_slots": 20, "title": f"ИЗО {name}"} for name in main.PLAN_ORDER})
    monkeypatch.setattr(main, "queue", asyncio.Queue())
    monkeypatch.setattr(main, "polza_image_queue", asyncio.Queue())
    monkeypatch.setattr(main, "jobs", {})
    monkeypatch.setattr(main, "images", {})
    monkeypatch.setattr(main, "_worker_gallery_quota", lambda *_: {"gallery_full": False})
    monkeypatch.setattr(main, "optimize_gallery_storage_for_user", lambda *a, **k: None)
    monkeypatch.setattr(main, "_reconcile_tariff_state", lambda *a, **k: None, raising=False)

    fake = Fake(cost=Decimal("3.00"))
    real_stat = media.os.stat
    def fixture_stat(path, *args, **kwargs):
        return SimpleNamespace(st_mode=stat.S_IFSOCK) if str(path) == media.SOCKET_PATH else real_stat(path, *args, **kwargs)
    monkeypatch.setenv(media.SOCKET_ENV, media.SOCKET_PATH)
    monkeypatch.setattr(media.os, "stat", fixture_stat)
    monkeypatch.setattr(media, "PolzaImagePrivateTransport", lambda **_: fake)
    current_health = {"key": "fixture-pza-image-1", "available": "2.99", "reads": 0}
    async def fake_health(_):
        current_health["reads"] += 1
        if current_health["available"] == "3.00" and current_health["reads"] == 2:
            await asyncio.sleep(2.15)  # Cold response after the former early cutoff.
        return {"verified": True, "keyUsageRub": {"limit_remaining": None},
                "balanceRub": {"amount": "30", "available": current_health["available"]}}
    monkeypatch.setattr(media, "check_polza_key", fake_health)
    monkeypatch.setattr(main.OPENROUTER_SECRET_STORE, "get", lambda _name: current_health["key"])
    monkeypatch.setattr(media, "requeue", lambda *args: None)
    payload = {"provider": "polza", "mode": "text_to_image", "prompt": "Green", "modelProfile": MODEL_ID}
    client = TestClient(main.app)
    preview = {"X-IZO-Image-Quote-Only": "1"}
    monkeypatch.delenv("IZO_POLZA_IMAGE_ADMISSION_ENABLED", raising=False)
    disabled = client.post("/api/generate", json=payload, headers=preview)
    assert disabled.status_code == 503 and disabled.json()["detail"] == "IMAGE_GENERATION_UNAVAILABLE"
    monkeypatch.setenv("IZO_POLZA_IMAGE_ADMISSION_ENABLED", "1")
    plans = ["plus"]
    if plan == "free":
        # Admin access via legacy customer tiers, or an explicit Free grant for a regular user.
        from fastapi import FastAPI
        from app.api.routers.polza_admin import create_polza_admin_router
        audit = []
        ops = FastAPI()
        ops.include_router(create_polza_admin_router(SimpleNamespace(
            db=main.db, require_admin=lambda _: trusted, secret_get=lambda _: current_health["key"],
            record_audit=lambda *args, **kw: audit.append(args[1]),
        )), prefix="/api/admin")
        endpoint = "/api/admin/polza/image-policy"
        with TestClient(ops) as operator:
            state = operator.get(endpoint).json()
            assert state["runtimeState"] == "ready"
            plans = ["mini", "plus", "pro", "business"] if admin_session else ["free"]
            put = operator.put(endpoint, json={"revision": state["revision"], "policy": BASE_POLICY | {"plans": plans}})
            assert put.status_code == 200
            assert operator.get(endpoint).json()["policy"]["plans"] == plans
            assert audit == ["admin_polza_image_policy_saved"]
            assert not fake.calls and main.polza_image_queue.empty()
    lack = client.post("/api/generate", json=payload, headers=preview)
    assert lack.status_code == 503 and current_health["reads"] == 1
    assert main.polza_image_queue.empty() and not fake.calls
    current_health.update(key="fixture-pza-image-2", available="3.00")
    quote = client.post("/api/generate", json=payload, headers=preview)
    assert quote.status_code == 200, quote.text
    data = quote.json()
    assert data["priceRub"] == "4.01" and data["tokens"] == 9
    assert not fake.calls
    with main.db() as conn:
        conn.execute("UPDATE users SET plan=?, role='user' WHERE id='owner'", ("free" if admin_session else "mini",))
    locked = client.post("/api/generate", json=payload, headers=preview)
    assert locked.status_code == 200 and locked.json() == {
        "model": MODEL_ID, "availability": "plan_locked", "requiredPlans": plans,
        "requiredPlanLabels": {p: "ИЗО " + p for p in plans}, "unit": "image",
    }
    reject = client.post("/api/generate", json=payload, headers={
        "Idempotency-Key": "tests-only-locked", "X-IZO-Image-Quote": data["quote"],
    })
    assert reject.status_code == 503
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM token_ledger WHERE user_id='owner'").fetchone()[0] == 0
        conn.execute("UPDATE users SET plan=?, role=? WHERE id='owner'",
                     (plan, "admin" if admin_session else "user"))
    assert main.polza_image_queue.empty() and not fake.calls
    assert client.post("/api/generate", json=payload).status_code == 400
    headers = {"Idempotency-Key": "tests-only", "X-IZO-Image-Quote": data["quote"]}
    stale = client.post("/api/generate", json=payload, headers=headers | {"X-IZO-Image-Quote": "stale"})
    assert stale.status_code == 409, stale.text
    with main.db() as conn:
        conn.execute("UPDATE admin_settings SET value_json=? WHERE key=?", (json.dumps(snap | {"fetchedAt": "2020-01-01T00:00:00+00:00"}), CATALOG_SETTINGS_KEY))
    hidden = client.post("/api/generate", json=payload, headers=preview)
    assert hidden.status_code == 503 and hidden.json()["detail"] == disabled.json()["detail"]
    with main.db() as conn:
        conn.execute("UPDATE admin_settings SET value_json=? WHERE key=?", (json.dumps(snap), CATALOG_SETTINGS_KEY))
    fake.enabled = False  # Existing socket alone does not permit a paid reservation.
    assert client.post("/api/generate", json=payload, headers=preview).status_code == 503
    assert client.post("/api/generate", json=payload, headers=headers).status_code == 503
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM token_ledger WHERE user_id='owner'").fetchone()[0] == 0
    assert main.polza_image_queue.empty() and not fake.calls
    fake.enabled = True
    first = client.post("/api/generate", json=payload, headers=headers)
    assert first.status_code == 200, first.text
    accepted = first.json()
    assert accepted["tokenCost"] == 9 and accepted["dailyTokenPart"] == 0 and accepted["tokenBalance"] == 91
    jid = accepted["id"]
    current_health.update(key="fixture-pza-image-3", available="0")
    assert client.post("/api/generate", json=payload, headers=preview).status_code == 503
    assert client.post("/api/generate", json=payload, headers=headers | {"Idempotency-Key": "tests-new"}).status_code == 503
    assert client.post("/api/generate", json=payload, headers=headers).json()["id"] == jid
    assert main.polza_image_queue.qsize() == 1 and main.queue.empty()
    assert client.post(f"/api/jobs/{jid}/cancel").status_code == 409

    async def work(job):
        from app.services.generation_worker import process_generation_job
        await process_generation_job(jid, job, main.GenerateRequest(**job["request"]),
                                     main._generation_worker_runtime(), started_at=main.time.perf_counter())
    cancelled = main.jobs[jid] | {"status": "cancelled"}
    asyncio.run(work(cancelled))
    assert not fake.calls
    fake.enabled = False  # Relay may fail after reservation but before the first claim.
    asyncio.run(work(main.jobs[jid]))
    assert main.jobs[jid]["status"] == "queued" and not fake.calls
    with main.db() as conn:
        snap = conn.execute("SELECT meta_json FROM token_ledger WHERE user_id='owner' AND delta=-9").fetchone()[0]
        assert "polzaImageDispatchV1" not in json.loads(snap)
    fake.enabled = True
    asyncio.run(work(main.jobs[jid]))
    assert fake.calls == [("POST", "Green")]
    assert main.reconcile_stale_generation_state()["refunds_created"] == 0
    with main.db() as conn:
        pending = main.generation_recovery.resumable_polza_images(conn)
    assert len(pending) == 1 and pending[0]["id"] == jid and pending[0]["polzaPolls"] == 2
    assert pending[0]["tokenCost"] == accepted["tokenCost"]
    main.jobs.clear()
    asyncio.run(work(pending[0]))
    assert fake.calls == [("POST", "Green"), ("GET", "gen_9876543210123456789"), ("GET artifact", "gen_9876543210123456789")]
    done = client.get(f"/api/jobs/{jid}").json()
    assert done["status"] == "completed" and Decimal(done["polzaCostRub"]) == Decimal("3.00")
    assert done["tokenCost"] == 9 and client.post("/api/generate", json=payload, headers=headers).json()["tokenCost"] == 9
    assert (done["width"], done["height"]) == (32, 32)
    assert done["resultImageId"] and client.get(done["resultUrl"]).status_code == 200
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM images WHERE job_id=? AND user_id='owner'", (jid,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM token_ledger WHERE user_id='owner' AND delta=-9").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM generation_refunds WHERE job_id=?", (jid,)).fetchone()[0] == 0
    trusted["legacy_user_id"] = "stranger"
    assert client.get(f"/api/jobs/{jid}").status_code == 404
