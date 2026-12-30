"""Password-only production signup runs against an isolated app DB and fake quote."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

import main
from app.services.polza_media_access import audiences
from test_social_account_verification import login, production_db, register
from test_support.browser_origin import BROWSER_ORIGIN


@pytest.mark.parametrize("bots", [False, True])
def test_standalone_session_repeat_login_and_quote_without_debit(production_db, monkeypatch, bots):
    monkeypatch.delenv("IZO_SIGNUP_MINI_TRIAL", raising=False)
    monkeypatch.setattr(main, "bot_login_available", lambda _: bots)
    client = TestClient(main.app)
    address = "Independent@example.com"
    created = register(client, address)
    assert created.status_code == 200
    user = created.json()
    assert not user["requires_email_verification"] and not user["social_verification_pending"]
    assert client.get("/api/me-v2").json()["internal_user_id"] == user["internal_user_id"]
    other = TestClient(main.app)
    assert login(other, address.lower()).json()["internal_user_id"] == user["internal_user_id"]
    assert other.get("/api/me-v2").json()["account"]["plan"] == "free"
    seen = []

    async def quote(error, key, connect, state, req, user_id, tariff_config):
        with closing(connect()) as conn:
            seen.append((user_id, audiences(conn, user_id)))
        return {"availability": "plan_locked", "requiredPlans": ["mini"]}

    monkeypatch.setattr(main.polza_image_runtime, "app_ready_offer", quote)
    response = other.post(
        "/api/generate",
        headers={**BROWSER_ORIGIN, "X-IZO-Image-Quote-Only": "1"},
        json={"provider": "polza", "modelProfile": "polza:bytedance/seedream-4",
              "mode": "text_to_image", "prompt": "Quote preview", "width": 1024, "height": 1024},
    )
    assert response.status_code == 200 and response.json()["availability"] == "plan_locked"
    assert seen == [(user["legacy_user_id"], ("free",))]
    with closing(main.db()) as conn:
        uid = (user["internal_user_id"],)
        owner = conn.execute(
            "SELECT plan, role, token_balance, email_verified_at FROM users WHERE internal_user_id=?", uid,
        ).fetchone()
        assert tuple(owner) == ("free", "user", 0, None)
        assert [row[0] for row in conn.execute(
            "SELECT verified_at FROM auth_identities WHERE internal_user_id=?", uid,
        )] == [None]
        assert not conn.execute("SELECT 1 FROM account_verifications WHERE internal_user_id=?", uid).fetchone()
        assert not conn.execute("SELECT 1 FROM token_ledger WHERE user_id=?", (user["legacy_user_id"],)).fetchone()


@pytest.mark.parametrize("iteration", range(2))
def test_concurrent_signup_has_one_owner(production_db, iteration, monkeypatch):
    monkeypatch.setenv("IZO_SIGNUP_MINI_TRIAL", "1")
    barrier = Barrier(2)
    email = f"parallel-{iteration}@example.com"

    def signup(address):
        client = TestClient(main.app)
        barrier.wait(timeout=10)
        response = register(client, address)
        return response.status_code, client.get("/api/me-v2").status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(signup, [email, email.upper()])) == [(200, 200), (409, 401)]
    with closing(main.db()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tariff_token_grants WHERE source='signup'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM users WHERE email=?", (email,)).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM auth_passwords p JOIN auth_identities a "
            "ON a.internal_user_id=p.internal_user_id WHERE a.provider_user_id=?", (email,),
        ).fetchone()[0] == 1


def test_signup_cannot_claim_passwordless_email(production_db):
    email = "prior@example.com"
    with closing(main.db()) as conn, conn:
        uid, _ = main.email_otp_upsert_identity(conn, email, "2026-01-01T00:00:00+00:00")
    client = TestClient(main.app)
    assert register(client, email).status_code == 409
    assert client.get("/api/me-v2").status_code == 401
    with closing(main.db()) as conn:
        assert not conn.execute("SELECT 1 FROM auth_passwords WHERE internal_user_id=?", (uid,)).fetchone()


def test_failed_registration_rolls_back_identity_and_consents(production_db, monkeypatch):
    address = "rollback@example.com"

    def offline(*args, **kwargs):
        raise RuntimeError("test transaction failure")

    client = TestClient(main.app, raise_server_exceptions=False)
    with monkeypatch.context() as patch:
        patch.setattr(main, "record_login_attempt", offline)
        assert register(client, address).status_code == 500
    assert client.get("/api/me-v2").status_code == 401
    with closing(main.db()) as conn:
        assert not conn.execute("SELECT 1 FROM users WHERE email=?", (address,)).fetchone()
        assert not conn.execute(
            "SELECT 1 FROM auth_identities WHERE provider_user_id=?", (address,),
        ).fetchone()
    assert register(client, address).status_code == 200


def test_mini_once_without_false_verification(production_db, monkeypatch):
    monkeypatch.setenv("IZO_SIGNUP_MINI_TRIAL", "1")
    email = "new-mini@example.com"
    client = TestClient(main.app)
    created = register(client, email)
    assert created.status_code == 200
    user = created.json()
    assert not user["requires_email_verification"]
    account = client.get("/api/me-v2").json()["account"]
    assert account["plan"] == "mini" and account["role"] == "user"
    assert account["token_balance"] > 0
    start = main.datetime.fromisoformat(account["plan_started_at"])
    assert main.datetime.fromisoformat(account["plan_expires_at"]) == main.add_calendar_months(start, 1)
    other = TestClient(main.app)
    assert login(other, email).status_code == 200
    assert register(other, email.upper()).status_code == 409
    with closing(main.db()) as conn, conn:
        uid = user["internal_user_id"]
        legacy = user["legacy_user_id"]
        assert audiences(conn, legacy) == ("mini",)
        assert not conn.execute("SELECT email_verified_at FROM users WHERE id=?", (legacy,)).fetchone()[0]
        assert not conn.execute(
            "SELECT verified_at FROM auth_identities WHERE internal_user_id=?", (uid,),
        ).fetchone()[0]
        assert main.email_otp_upsert_identity(conn, email, main.datetime.now(main.timezone.utc).isoformat()) == (uid, legacy)
        row = conn.execute(
            "SELECT plan_started_at,plan_expires_at,token_balance FROM users WHERE id=?", (legacy,),
        ).fetchone()
        assert tuple(row) == (account["plan_started_at"], account["plan_expires_at"], account["token_balance"])
        assert conn.execute(
            "SELECT COUNT(*) FROM tariff_token_grants WHERE internal_user_id=? AND source='signup'", (uid,),
        ).fetchone()[0] == 1


@pytest.mark.parametrize("iteration", range(2))
def test_parallel_different_addresses_same_client_get_one_trial(production_db, monkeypatch, iteration):
    monkeypatch.setenv("IZO_SIGNUP_MINI_TRIAL", "1")
    barrier = Barrier(2)

    def visit(number):
        client = TestClient(main.app)
        barrier.wait(timeout=10)
        assert register(client, f"separate-{iteration}-{number}@example.com").status_code == 200
        return client.get("/api/me-v2").json()["account"]["plan"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(visit, [1, 2])) == ["free", "mini"]


def test_registration_limits_do_not_prevent_login(production_db, monkeypatch):
    monkeypatch.setenv("IZO_SIGNUP_MINI_TRIAL", "1")
    plans = []
    for i in range(4):
        client = TestClient(main.app, headers={"user-agent": f"client-{i}"})
        assert register(client, f"quota-{i}@example.com").status_code == 200
        plans.append(client.get("/api/me-v2").json()["account"]["plan"])
    assert plans == ["mini", "mini", "mini", "free"]


def test_quota_even_if_mini_has_no_monthly_credits(production_db, monkeypatch):
    monkeypatch.setenv("IZO_SIGNUP_MINI_TRIAL", "1")
    original = main.get_tariff_config

    def tariffs(*args, **kwargs):
        config = original(*args, **kwargs)
        return {**config, "mini": {**config["mini"], "monthly_tokens": 0}}

    monkeypatch.setattr(main, "get_tariff_config", tariffs)
    for i, expected in enumerate(("mini", "free")):
        client = TestClient(main.app)
        assert register(client, f"zero-{i}@example.com").status_code == 200
        assert client.get("/api/me-v2").json()["account"]["plan"] == expected


def test_global_quota_and_expiry(production_db, monkeypatch):
    from app.security.account_verification import _password_intro_allowed
    monkeypatch.setenv("IZO_SIGNUP_MINI_TRIAL", "1")
    now = main.datetime.now(main.timezone.utc)
    with closing(main.db()) as conn, conn:
        for i in range(25):
            assert _password_intro_allowed(conn, now.isoformat(), "other", "desktop")
            conn.execute(
                """INSERT INTO user_consents
                   (id, internal_user_id, consent_type, document_version, accepted, accepted_at, metadata_json)
                   VALUES (?, ?, 'terms', 'v1', 1, ?, '{"miniAtSignup":true}')""",
                (str(i), str(i), now.isoformat()),
            )
        assert not _password_intro_allowed(conn, now.isoformat(), "other", "desktop")
        assert _password_intro_allowed(conn, (now + main.timedelta(days=2)).isoformat(), "other", "desktop")
