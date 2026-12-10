"""Managed release startup must accept the v9 schema head declared by the contract.

The release manifest producer stamps ``schema_compatibility`` from
``architecture/contract.json``. Migration v9 (``phone_chat_provider_cost_rub``)
is the current head applied by the standard startup, so a contract that still
declares ``max_version = 8`` makes a managed production startup fail closed on
the very next restart after the upgrade: ``SCHEMA_VERSION_INCOMPATIBLE``.
These tests reproduce that through the real manifest producer, the real
identity loader and the exact identity/schema-guard/init_db sequence that
``main.startup()`` performs (backend/main.py, managed block), on a synthetic
v8 copy built with the standard schema preparers. They also pin that old
manifests and the old entry guard stay fail-closed on v9, that v10 and
tampered artifacts remain rejected, and that the stored provider price
survives the managed upgrade and restart.
"""
from __future__ import annotations

import json
import platform
from contextlib import closing
from pathlib import Path

import pytest

import main
from app.database import migrations
from app.database.migrations import (
    PHONE_CHAT_PROVIDER_COST_RUB_MIGRATION,
    PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION,
    RELEASE_FINISH_MIGRATION,
)
from app.release_identity import (
    ReleaseIdentityError,
    assert_release_schema_compatible,
    expected_project_python,
    load_runtime_release_identity,
    parse_release_manifest,
)
from app.services import phone_chat_history
from tools.build_release_manifest import build_manifest


GIT_SHA = "e" * 40
RELEASE_ID = f"{GIT_SHA[:12]}-20261209000000"
BUILT_AT = "2026-12-09T00:00:00+00:00"
USER_LEGACY_ID = "managed-user"
USER_INTERNAL_ID = "internal-managed-user"


def _user_version() -> int:
    with closing(main.db()) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _columns(table: str) -> set[str]:
    with closing(main.db()) as conn:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _v9_ledger_count() -> int:
    with closing(main.db()) as conn:
        return int(conn.execute(
            "SELECT COUNT(*) FROM schema_migrations WHERE version = ?",
            (PHONE_CHAT_PROVIDER_COST_RUB_MIGRATION.version,),
        ).fetchone()[0])


def _contract_schema_bounds() -> dict[str, int]:
    """Schema bounds exactly as the manifest producer reads them."""
    root = Path(__file__).resolve().parents[1]
    contract = json.loads((root / "architecture" / "contract.json").read_text(encoding="utf-8"))
    bounds = contract["release_contract"]["schema_compatibility"]
    return {"min_version": int(bounds["min_version"]), "max_version": int(bounds["max_version"])}


def _release_manifest_path(repo_root: Path) -> Path:
    return repo_root / ".runtime" / "releases" / "frontend" / RELEASE_ID / "release-manifest.json"


def _managed_repo(tmp_path: Path, bounds: dict[str, int]) -> tuple[Path, Path, Path]:
    repo_root = tmp_path / "managed-repo"
    backend_root = repo_root / "backend"
    release_dir = _release_manifest_path(repo_root).parent
    release_dir.mkdir(parents=True)
    (release_dir / "index.html").write_text("<html>release</html>\n", encoding="utf-8")
    manifest = build_manifest(
        release_path=release_dir,
        release_id=RELEASE_ID,
        git_sha=GIT_SHA,
        built_at=BUILT_AT,
        python_version=platform.python_version(),
        node_version="24.14.1",
        schema_min_version=bounds["min_version"],
        schema_max_version=bounds["max_version"],
    )
    _release_manifest_path(repo_root).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    venv_python = expected_project_python(backend_root)
    venv_python.parent.mkdir(parents=True)
    venv_python.write_bytes(b"fixture executable")
    return repo_root, backend_root, venv_python


def _managed_startup(repo_root: Path, backend_root: Path, venv_python: Path) -> None:
    """Run the managed identity load plus the exact startup schema-gate sequence."""
    identity = load_runtime_release_identity(
        environment={
            "APP_ENV": "production",
            "IZO_RELEASE_MANIFEST": str(_release_manifest_path(repo_root)),
        },
        repo_root=repo_root,
        backend_root=backend_root,
        python_executable=venv_python,
        python_version=platform.python_version(),
    )
    assert identity.managed is True
    with closing(main.db()) as conn:
        schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    assert_release_schema_compatible(identity, schema_version)
    main.init_db()


def _seed_v8_copy() -> None:
    """Build the pre-v9 schema with the standard preparers, stopping at v8.

    This mirrors the schema steps of ``main.init_db()`` minus the migration
    under test: exactly the synthetic v8 copy a live deployment holds before
    the v9 release package is applied.
    """
    with closing(main.db()) as conn, conn:
        migrations.ensure_migration_ledger(
            conn, supported_version=RELEASE_FINISH_MIGRATION.version,
        )
        now = BUILT_AT
        main.prepare_core_schema_group(conn)
        main.ensure_outbox_schema(conn)
        main.seed_core_defaults(conn, now=now)
        main.prepare_identity_schema_group(conn, now=now)
        main.initialize_media_schema_group(conn)
        main.migrate_video_storage_tariffs(conn, now=now)
        main.seed_default_challenge(conn, now=now)
        main.finalize_identity_schema_group(
            conn, now=now, ensure_public_user_code=main.ensure_public_user_code,
        )
        migrations.finalize_legacy_schema_baseline(conn, applied_at=now)
        migrations.apply_admin_notifications_migration(conn, applied_at=now)
        migrations.apply_admin_notification_delivery_migration(conn, applied_at=now)
        migrations.apply_account_verification_migration(conn, applied_at=now)
        migrations.apply_phone_chat_history_migration(conn, applied_at=now)
        migrations.apply_generation_trial_migration(conn, applied_at=now)
        migrations.apply_phone_chat_request_lifecycle_migration(conn, applied_at=now)
        migrations.apply_release_finish_migration(conn, applied_at=now)
        conn.execute(
            "INSERT INTO users (id,internal_user_id,role,plan,token_balance,created_at,last_login_at,"
            "plan_started_at,plan_expires_at,plan_next_token_grant_at,plan_monthly_token_grant) "
            "VALUES (?,?,'user','mini',10,?,?,'2020-01-01T00:00:00+00:00','2099-01-01T00:00:00+00:00',"
            "'2020-02-01T00:00:00+00:00',50)",
            (USER_LEGACY_ID, USER_INTERNAL_ID, now, now),
        )


def test_managed_startup_applies_v9_and_restart_stays_green(tmp_path, monkeypatch):
    monkeypatch.delenv("IZO_PREPROD_PRESERVE_HISTORY", raising=False)
    _seed_v8_copy()
    assert _user_version() == RELEASE_FINISH_MIGRATION.version
    assert "provider_cost_rub" not in _columns("phone_chat_messages")
    repo_root, backend_root, venv_python = _managed_repo(tmp_path, _contract_schema_bounds())

    _managed_startup(repo_root, backend_root, venv_python)
    assert _user_version() == PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION.version
    assert _v9_ledger_count() == 1

    _managed_startup(repo_root, backend_root, venv_python)
    assert _user_version() == PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION.version
    assert _v9_ledger_count() == 1, "restart must not duplicate the v9 ledger entry"


def test_price_write_survives_managed_upgrade_and_restart(tmp_path, monkeypatch):
    monkeypatch.delenv("IZO_PREPROD_PRESERVE_HISTORY", raising=False)
    _seed_v8_copy()
    with closing(main.db()) as conn, conn:
        thread = phone_chat_history.create_thread(conn, USER_LEGACY_ID, title="Цена", context_chars=1000)
    thread_id = str(thread["id"])
    repo_root, backend_root, venv_python = _managed_repo(tmp_path, _contract_schema_bounds())

    _managed_startup(repo_root, backend_root, venv_python)
    with closing(main.db()) as conn, conn:
        phone_chat_history.add_exchange(
            conn, USER_LEGACY_ID, thread_id,
            user_content="Сколько стоит?", assistant_content="0.42 ₽.",
            provider="polza", model="polza:chat-small", tools=[],
            charged_tokens=0, token_kind="none", provider_cost_rub="0.42",
        )

    _managed_startup(repo_root, backend_root, venv_python)
    with closing(main.db()) as conn:
        messages = phone_chat_history.list_messages(conn, USER_LEGACY_ID, thread_id)
    stored = [message["providerCostRub"] for message in messages if message["providerCostRub"]]
    assert stored == ["0.42"], messages


def test_old_manifest_and_old_guard_stay_fail_closed_on_v9(monkeypatch):
    monkeypatch.delenv("IZO_PREPROD_PRESERVE_HISTORY", raising=False)
    main.init_db()
    assert _user_version() == PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION.version

    old_payload = {
        "manifest_version": 1,
        "release_id": RELEASE_ID,
        "git_sha": GIT_SHA,
        "dirty": False,
        "built_at": BUILT_AT,
        "frontend_asset_manifest_hash": "sha256:" + "b" * 64,
        "frontend_asset_count": 1,
        "python_version": platform.python_version(),
        "node_version": "24.14.1",
        "schema_compatibility": {"min_version": 1, "max_version": 8},
    }
    old_identity = parse_release_manifest(old_payload)
    with pytest.raises(ReleaseIdentityError) as error:
        assert_release_schema_compatible(
            old_identity, PHONE_CHAT_PROVIDER_COST_RUB_MIGRATION.version,
        )
    assert error.value.codes == ("SCHEMA_VERSION_INCOMPATIBLE",)

    with closing(main.db()) as conn:
        with pytest.raises(RuntimeError, match="DATABASE_SCHEMA_VERSION_UNSUPPORTED"):
            migrations.ensure_migration_ledger(
                conn, supported_version=RELEASE_FINISH_MIGRATION.version,
            )


def test_v10_schema_stays_rejected_under_managed_startup(tmp_path, monkeypatch):
    monkeypatch.delenv("IZO_PREPROD_PRESERVE_HISTORY", raising=False)
    main.init_db()
    unsupported_future_version = _contract_schema_bounds()["max_version"] + 1
    with closing(main.db()) as conn:
        conn.execute(f"PRAGMA user_version = {unsupported_future_version}")
    repo_root, backend_root, venv_python = _managed_repo(tmp_path, _contract_schema_bounds())

    with pytest.raises(ReleaseIdentityError) as error:
        _managed_startup(repo_root, backend_root, venv_python)
    assert "SCHEMA_VERSION_INCOMPATIBLE" in error.value.codes


def test_tampered_frontend_artifact_is_rejected(tmp_path, monkeypatch):
    monkeypatch.delenv("IZO_PREPROD_PRESERVE_HISTORY", raising=False)
    _seed_v8_copy()
    repo_root, backend_root, venv_python = _managed_repo(tmp_path, _contract_schema_bounds())
    (_release_manifest_path(repo_root).parent / "index.html").write_text("tampered\n", encoding="utf-8")

    with pytest.raises(ReleaseIdentityError) as error:
        _managed_startup(repo_root, backend_root, venv_python)
    assert "FRONTEND_ASSET_MANIFEST_HASH_MISMATCH" in error.value.codes
