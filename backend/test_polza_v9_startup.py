"""Polza v9 (phone_chat_provider_cost_rub) must run inside the standard startup path.

The lane-B experiment added migration v9 and a service write to the
``provider_cost_rub`` column, but ``main.init_db()`` stopped at v8, so a real
application startup never applied the migration and the standard chat write
failed against the v8 schema. These tests pin the startup wiring through the
real startup migration entry (the exact call the FastAPI startup performs),
its idempotency, record preservation, the standard read/write APIs and the
untouched future-schema rejection guard.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

import main
from app.database.migrations import PHONE_CHAT_PROVIDER_COST_RUB_MIGRATION
from app.services import phone_chat_history


USER_INTERNAL_ID = "internal-polza-user"
USER_LEGACY_ID = "polza-user"


def _user_version() -> int:
    with closing(main.db()) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _v9_ledger_rows() -> list[tuple]:
    with closing(main.db()) as conn:
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT version, name, checksum FROM schema_migrations "
                "WHERE version = ? ORDER BY version",
                (PHONE_CHAT_PROVIDER_COST_RUB_MIGRATION.version,),
            )
        ]


def _record_fingerprint() -> dict[str, list[tuple]]:
    with closing(main.db()) as conn:
        result = {}
        for table in ("users", "phone_chat_threads", "phone_chat_messages", "images"):
            result[table] = [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
        return result


def _standard_startups(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    """Run the real startup migration entry the application lifespan calls."""
    monkeypatch.delenv("IZO_PREPROD_PRESERVE_HISTORY", raising=False)
    for _ in range(count):
        main.init_db()


def _seed_pre_upgrade_records(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Seed user, chat thread with history and a gallery image in the deployed
    v8 shapes (no provider_cost_rub column), then return the resolved ids."""
    monkeypatch.setattr(main, "TRUSTED_COOKIE_SECURE", False)
    now = "2026-08-20T00:00:00+00:00"
    with closing(main.db()) as conn, conn:
        conn.execute(
            "INSERT INTO users (id,internal_user_id,role,plan,token_balance,created_at,last_login_at,"
            "plan_started_at,plan_expires_at,plan_next_token_grant_at,plan_monthly_token_grant) "
            "VALUES (?,?,'user','mini',123,?,?,'2020-01-01T00:00:00+00:00','2099-01-01T00:00:00+00:00',"
            "'2020-02-01T00:00:00+00:00',50)",
            (USER_LEGACY_ID, USER_INTERNAL_ID, now, now),
        )
        thread = phone_chat_history.create_thread(conn, USER_LEGACY_ID, title="Погода", context_chars=60000)
        thread_id = str(thread["id"])
        conn.execute(
            "INSERT INTO phone_chat_messages (id, thread_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
            ("msg-before-v9", thread_id, "user", "Какая погода?", now),
        )
        conn.execute(
            "INSERT INTO images (id, user_id, job_id, url, thumbnail_url, width, height, mode, provider, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("img-polza-1", USER_LEGACY_ID, None, "https://example.invalid/polza.png", "", 32, 32,
             "text_to_image", "fixture", now),
        )
    session = main.create_auth_session(
        USER_INTERNAL_ID, USER_LEGACY_ID, provider="web_email", platform="web_desktop",
    )
    return {"session_token": str(session["session_token"]), "legacy_user_id": USER_LEGACY_ID, "thread_id": thread_id}


def test_standard_startup_applies_v9_ledger_exactly_once(monkeypatch):
    _standard_startups(monkeypatch, 1)
    assert _user_version() == main.PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION.version
    rows = _v9_ledger_rows()
    assert len(rows) == 1, f"expected exactly one v9 ledger entry, got {rows!r}"
    assert rows[0][1] == "phone_chat_provider_cost_rub"
    assert rows[0][2] == PHONE_CHAT_PROVIDER_COST_RUB_MIGRATION.checksum


def test_restart_after_records_is_idempotent_and_preserves_them(monkeypatch):
    _standard_startups(monkeypatch, 1)
    seeded = _seed_pre_upgrade_records(monkeypatch)
    before = _record_fingerprint()
    _standard_startups(monkeypatch, 2)
    assert _user_version() == main.PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION.version
    assert len(_v9_ledger_rows()) == 1, "repeat startups must not duplicate the v9 ledger entry"
    assert _record_fingerprint() == before
    assert seeded["thread_id"]


def test_standard_chat_write_read_and_gallery_survive_startup(monkeypatch):
    _standard_startups(monkeypatch, 1)
    seeded = _seed_pre_upgrade_records(monkeypatch)
    _standard_startups(monkeypatch, 1)

    with closing(main.db()) as conn, conn:
        phone_chat_history.add_exchange(
            conn, seeded["legacy_user_id"], seeded["thread_id"],
            user_content="А ночью?", assistant_content="Ночью +14 °C.",
            provider="polza", model="polza:chat-small", tools=[],
            charged_tokens=0, token_kind="none", provider_cost_rub="0.42",
        )
        messages = phone_chat_history.list_messages(conn, seeded["legacy_user_id"], seeded["thread_id"])

    assert [message["id"] for message in messages][0] == "msg-before-v9", "pre-upgrade message must survive"
    assistant = [message for message in messages if message["role"] == "assistant"]
    assert len(assistant) == 1
    assert assistant[0]["providerCostRub"] == "0.42"

    headers = {"Authorization": "Bearer " + seeded["session_token"]}
    client = TestClient(main.app)
    response = client.get(f"/api/phone/chat/threads/{seeded['thread_id']}/messages", headers=headers)
    assert response.status_code == 200, response.text
    listed = response.json()["messages"]
    assert any(item.get("providerCostRub") == "0.42" for item in listed), listed
    gallery = client.get("/api/gallery", headers=headers)
    assert gallery.status_code == 200, gallery.text
    assert any(item.get("id") == "img-polza-1" for item in gallery.json()), gallery.text


def test_future_schema_version_is_still_rejected(monkeypatch):
    from app.database.migrations import STUDIO_QA_REGISTRY_MIGRATION

    _standard_startups(monkeypatch, 1)
    with closing(main.db()) as conn, conn:
        conn.execute(f"PRAGMA user_version = {STUDIO_QA_REGISTRY_MIGRATION.version + 1}")
    with pytest.raises(RuntimeError, match="DATABASE_SCHEMA_VERSION_UNSUPPORTED"):
        main.init_db()


def test_interrupted_v9_step_leaves_no_orphan_and_repeat_startup_completes(monkeypatch):
    """The additive column and its ledger row commit together, never alone.

    A failure between the v9 ALTER and its ledger record must roll the
    column back with the caller's transaction (no schema ahead of the
    ledger), and the repeated startups after recovery must still land
    exactly one ledger entry.
    """
    from app.database import migrations as migrations_module

    real_record = migrations_module.record_applied_migration

    def interrupt_v9_ledger(conn, migration, *, applied_at):
        if migration is migrations_module.PHONE_CHAT_PROVIDER_COST_RUB_MIGRATION:
            raise RuntimeError("simulated interruption before the v9 ledger commit")
        return real_record(conn, migration, applied_at=applied_at)

    monkeypatch.setattr(migrations_module, "record_applied_migration", interrupt_v9_ledger)
    with pytest.raises(RuntimeError, match="simulated interruption"):
        main.init_db()

    with closing(main.db()) as conn:
        tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "phone_chat_messages" in tables:
            columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(phone_chat_messages)")}
            assert "provider_cost_rub" not in columns, "the column must not survive without its ledger row"
        if "schema_migrations" in tables:
            orphan = conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version = ?",
                (PHONE_CHAT_PROVIDER_COST_RUB_MIGRATION.version,),
            ).fetchone()
            assert orphan is None

    monkeypatch.undo()
    _standard_startups(monkeypatch, 2)
    assert _user_version() == main.PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION.version
    assert len(_v9_ledger_rows()) == 1, "repeat startups after recovery must not duplicate the v9 ledger entry"