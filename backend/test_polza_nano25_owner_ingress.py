"""Actual auth, mounted endpoint, existing accounting and SQLite. No supplier I/O."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

import main
from app.api.routers.polza_nano25_owner_ingress import (
    NANO25_OWNER_PATH, Nano25IngressDeps, Nano25OperatorActivation, build_nano25_private_ingress,
)
from app.integrations.polza_media import NANO_BANANA_MODEL
from app.services.polza_catalog import save_refreshed
from app.services.polza_image_quote import NANO_BANANA_ID, image_policy_key, published_image_policy, quote_closed_nano25
from app.services.polza_nano25_worker_policy import GRANT, _session_digest
from test_generation_protection import make_trusted_session, temp_db  # noqa: F401

_JOB = "job_20261214_171800_31415926"
_OWNER = "nano-internal-owner"
_USER = "nano-legacy-owner"
_HEADERS = {"x-izo-nano25-action": "run"}


@pytest.fixture
def plan(temp_db, monkeypatch):
    monkeypatch.setenv("IZO_POLZA_NANO25_OWNER_ENABLED", "1")
    monkeypatch.setenv("IZO_POLZA_NANO25_INTERNAL_OWNER", _OWNER)
    monkeypatch.setenv("IZO_POLZA_NANO25_JOB_ID", _JOB)
    monkeypatch.setenv("IZO_POLZA_NANO25_APPROVED_RUB", "2.90")
    now = datetime.now(timezone.utc)
    with main.db() as conn:
        for iuid, user, role in ((_OWNER, _USER, "admin"), ("foreign-iuid", "foreign-admin", "admin"),
                                 ("ordinary-iuid", "ordinary-user", "user")):
            conn.execute("""INSERT INTO users
                         (id,internal_user_id,plan,language,role,token_balance,created_at,last_login_at)
                         VALUES (?,?,'mini','ru',?,100,?,?)""",
                         (user, iuid, role, now.isoformat(), now.isoformat()))
        row = dict(id=NANO_BANANA_ID, upstreamId=NANO_BANANA_MODEL, provider="polza", modelType="image",
                   currency="RUB", pricingConditional=False, quotedUnits=[{"unit":"per_request", "amount":"2.90"}])
        save_refreshed(conn, [row], now=now.isoformat())
        policy = {"enabled":False, "plans":["mini","plus","pro"], "retailRub":"4.84", "creditRub":"0.50", "supplierCapRub":"2.90"}
        conn.execute("INSERT INTO admin_settings(key,value_json,updated_at) VALUES (?,?,?)",
                     (image_policy_key(NANO_BANANA_ID), json.dumps(policy), now.isoformat()))
        with pytest.raises(ValueError, match="POLZA_IMAGE_DISABLED"):
            published_image_policy(conn, model_id=NANO_BANANA_ID)
        quote = replace(quote_closed_nano25(conn, plan="mini"), account_scope=_USER)
    monkeypatch.setattr(main, "_reconcile_tariff_state", lambda *a, **k: None, raising=False)
    session = make_trusted_session(_OWNER, _USER)
    activation = Nano25OperatorActivation(_JOB, _OWNER, _session_digest(session["session_id"]),
                                           "Green square", quote.fingerprint, Decimal("2.90"),
                                           now + timedelta(minutes=4))
    return activation, session


def _counts():
    with main.db() as conn:
        return tuple(conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
                     for table in ("jobs", "generation_admissions", "token_ledger", "generation_trial_reservations"))


def _api(activation, *, availability=None, charge=None, publish=None, connect=None, audit=None):
    reads, wakes = [], []

    async def ready(cap):
        reads.append(cap)
        if availability:
            await availability(cap)

    async def wake(job):
        # Both verified structures have committed before the exact newly owned worker wake.
        with main.db() as c:
            row = c.execute("SELECT meta_json FROM token_ledger WHERE user_id=?", (_USER,)).fetchone()
            assert json.loads(row[0])[GRANT]["job"] == _JOB
            assert c.execute("SELECT job_id FROM generation_admissions WHERE user_id=?", (_USER,)).fetchone()[0] == _JOB
        wakes.append(job)
        if publish:
            await publish(job)

    deps = Nano25IngressDeps(main.require_trusted_admin, connect or main.db, main.GenerateRequest,
                             charge or main.charge_generation_tokens, main.persist_job, ready, wake, audit or main.record_audit_log)
    app = FastAPI()
    app.add_api_route(NANO25_OWNER_PATH, build_nano25_private_ingress(deps, activation), methods=["POST"])
    return app, reads, wakes


def _request(app, token=None, **kw):
    headers = _HEADERS | ({"Cookie": f"{main.TRUSTED_SESSION_COOKIE_NAME}={token}"} if token else {})
    with TestClient(app, raise_server_exceptions=False) as c:
        return c.post(NANO25_OWNER_PATH, headers=headers, **kw)


def test_actual_ingress_two_concurrent_requests_one_owned_job_ledger_activation_and_wake(plan):
    activation, session = plan
    app, reads, wakes = _api(activation)
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: _request(app, session["session_token"]), range(2)))
    assert sorted(r.status_code for r in replies) == [200,201], [r.text for r in replies]
    assert all(r.json() == {"id": _JOB, "status": "queued"} for r in replies)
    assert len(wakes) == 1 and wakes[0]["id"] == _JOB and wakes[0]["tokenCost"] == 10
    assert 1 <= len(reads) <= 2 and set(reads) == {Decimal("2.90")}
    assert _counts() == (1,1,1,0)
    with main.db() as c:
        row = c.execute("SELECT delta,meta_json FROM token_ledger WHERE user_id=?", (_USER,)).fetchone()
        meta = json.loads(row["meta_json"])
        assert row["delta"] == -10 and meta["daily_part"] == 0
        assert meta["billing"]["quote_rub"] == "2.9"
        assert meta[GRANT]["session"] == activation.session_hash
        assert meta[GRANT]["expires"] == activation.expires_at.isoformat()
        assert session["session_id"] not in row["meta_json"]
        assert c.execute("SELECT token_balance FROM users WHERE id=?", (_USER,)).fetchone()[0] == 90
        audit = c.execute("SELECT action FROM audit_logs WHERE entity_id=?", (_JOB,)).fetchall()
        assert [row[0] for row in audit] == ["admin_polza_nano25_owner_admit"]


def test_wrong_admin_same_owner_other_session_ordinary_and_forged_payload_never_open_admission_db(plan):
    activation, owner = plan
    def deny_db():
        raise AssertionError("authorization must precede opening admission SQLite")
    app, reads, wakes = _api(activation, connect=deny_db)
    foreign = make_trusted_session("foreign-iuid","foreign-admin")
    ordinary = make_trusted_session("ordinary-iuid","ordinary-user")
    other = make_trusted_session(_OWNER,_USER)
    assert _request(app).status_code == 401
    for session in (foreign, ordinary, other):
        assert _request(app, session["session_token"]).status_code == 403
    assert _request(app, owner["session_token"], json={"prompt":"rogue","job_id":_JOB}).status_code == 400
    assert reads == wakes == [] and _counts() == (0,0,0,0)


@pytest.mark.parametrize("cause", ["expired", "no_plan", "price_changed", "budget", "unfunded", "revoked_during_readiness",
                                  "catalog_changed_during_readiness", "collision", "wrong_saved_tier", "draft_price_changed", "draft_missing"])
def test_invalid_activation_or_post_reservation_denial_rolls_back_job_ledger_and_wake(plan, cause):
    activation, auth = plan
    if cause == "expired":
        activation = replace(activation, expires_at=datetime.now(timezone.utc)-timedelta(seconds=1))
    if cause == "no_plan":
        activation = None
    if cause == "price_changed":
        activation = replace(activation, cap_rub=Decimal("2.91"))
    if cause == "unfunded":
        with main.db() as c:
            c.execute("UPDATE users SET token_balance=0 WHERE id=?", (_USER,))
    if cause in {"wrong_saved_tier","draft_price_changed","draft_missing"}:
        with main.db() as c:
            key = image_policy_key(NANO_BANANA_ID)
            if cause == "draft_missing":
                c.execute("DELETE FROM admin_settings WHERE key=?", (key,))
            elif cause == "wrong_saved_tier":
                c.execute("UPDATE admin_settings SET value_json=json_set(value_json,'$.plans',json_array('business')) WHERE key=?", (key,))
            else:
                c.execute("UPDATE admin_settings SET value_json=json_set(value_json,'$.retailRub','6.00') WHERE key=?", (key,))
    if cause == "collision":
        req = main.GenerateRequest(mode="text_to_image", provider="comfyui", prompt="other")
        main.persist_job({"id":_JOB,"userId":_USER,"mode":"text_to_image","provider":"comfyui",
                          "status":"completed","progress":100,"request":req.model_dump(),
                          "createdAt":datetime.now(timezone.utc).isoformat(),"tokenCost":0}, req)

    async def readiness(_):
        if cause == "budget":
            raise HTTPException(503, "FIXTURE_VENDOR_NO_FUNDS")
        if cause == "catalog_changed_during_readiness":
            with main.db() as c:
                save_refreshed(c, [], now=datetime.now(timezone.utc).isoformat())
        if cause == "revoked_during_readiness":
            with main.db() as c:
                c.execute("UPDATE auth_sessions SET revoked_at=? WHERE id=?",
                          (datetime.now(timezone.utc).isoformat(), auth["session_id"]))

    app, _, wakes = _api(activation, availability=readiness)
    expected = {"expired":403,"no_plan":403,"price_changed":409,"budget":503,"unfunded":402,
                "revoked_during_readiness":409,"catalog_changed_during_readiness":409,"collision":409,
                "wrong_saved_tier":409,"draft_price_changed":409,"draft_missing":409}
    response = _request(app, auth["session_token"])
    assert response.status_code == expected[cause], response.text
    assert not wakes and _counts() == (int(cause == "collision"),0,0,0)
    with main.db() as conn:
        assert conn.execute("SELECT token_balance FROM users WHERE id=?", (_USER,)).fetchone()[0] == (
            0 if cause == "unfunded" else 100)


def test_audit_failure_rolls_back_complete_activation(plan):
    activation, auth = plan

    def audit_failure(*args, **kwargs):
        raise HTTPException(503, "FIXTURE_AUDIT_UNAVAILABLE")

    app, _, wakes = _api(activation, audit=audit_failure)
    assert _request(app, auth["session_token"]).status_code == 503
    assert not wakes and _counts() == (0,0,0,0)
    with main.db() as c:
        assert c.execute("SELECT token_balance FROM users WHERE id=?", (_USER,)).fetchone()[0] == 100
