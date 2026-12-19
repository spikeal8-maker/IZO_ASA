"""Scratch evidence of deploy/rollback compatibility; not a migration hook."""
import sqlite3
import unittest
from datetime import datetime, timezone

from app.database import migrations as base
from app.database.studio_qa_registry_schema import apply, shape

SUPPORTED = max(
    base.PHONE_CHAT_PROVIDER_COST_RUB_MIGRATION.version,
    base.PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION.version,
)
STAMP = datetime(2026, 12, 19, tzinfo=timezone.utc).isoformat()


# The v11 definition is a fixture: release/startup still support v10 only.
CANDIDATE = base.MigrationDefinition(
    11, "studio_qa_registry",
    "sha256:004b88cdfdc34ca45c01ce50c9ab297963ce7706569146bca9e878271a96c2f5",
)

def apply_candidate(conn, *, applied_at):
    return apply(
        conn, ledger_version=base.sqlite_user_version, ensure_ledger=base.ensure_migration_ledger,
        record=base.record_applied_migration, migration=CANDIDATE,
        previous=base.PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION, applied_at=applied_at,
    )


class BackwardsStartupEvidence(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        with self.conn:
            base.ensure_migration_ledger(self.conn, supported_version=SUPPORTED)
            base.record_applied_migration(
                self.conn, base.PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION,
                applied_at=STAMP,
            )
            self.conn.execute("CREATE TABLE ordinary (id TEXT PRIMARY KEY, body TEXT)")
            self.conn.execute("INSERT INTO ordinary VALUES ('job', 'preserve')")

    def legacy_snapshot(self):
        return (
            base.sqlite_user_version(self.conn),
            [tuple(row) for row in self.conn.execute("SELECT * FROM schema_migrations ORDER BY version")],
            [tuple(row) for row in self.conn.execute("SELECT * FROM ordinary")],
        )

    def test_versioned_qa_schema_cannot_be_opened_by_exact_current_guard(self):
        migration = base.MigrationDefinition(11, "hypothetical_qa", "sha256:" + "1" * 64)
        with self.conn:
            base.record_applied_migration(self.conn, migration, applied_at=STAMP)
        snapshot = self.legacy_snapshot()
        with self.assertRaisesRegex(RuntimeError, "^DATABASE_SCHEMA_VERSION_UNSUPPORTED$"):
            base.ensure_migration_ledger(self.conn, supported_version=SUPPORTED)
        self.assertEqual(self.legacy_snapshot(), snapshot)
        # Lowering the PRAGMA would not make the ledger compatible either.
        try:
            self.conn.execute("PRAGMA user_version = 10")
            with self.assertRaisesRegex(RuntimeError, "^MIGRATION_LEDGER_VERSION_UNSUPPORTED$"):
                base.ensure_migration_ledger(self.conn, supported_version=SUPPORTED)
        finally:
            self.conn.execute("PRAGMA user_version = 11")

    def test_migration_and_schema_commit_exactly_once(self):
        before = self.legacy_snapshot()
        self.assertTrue(apply_candidate(self.conn, applied_at=STAMP))
        self.assertGreater(len(shape(self.conn)), 0)
        version, ledger, ordinary = self.legacy_snapshot()
        self.assertEqual(version, CANDIDATE.version)
        self.assertEqual(ledger[:-1], before[1])
        self.assertEqual(ledger[-1], (11, CANDIDATE.name, CANDIDATE.checksum, STAMP))
        self.assertEqual(ordinary, before[2])
        self.assertFalse(apply_candidate(self.conn, applied_at=STAMP))
        with self.assertRaisesRegex(RuntimeError, "^DATABASE_SCHEMA_VERSION_UNSUPPORTED$"):
            base.ensure_migration_ledger(self.conn, supported_version=SUPPORTED)

    def test_late_ledger_denial_rolls_back_every_registry_object(self):
        before = self.legacy_snapshot()
        def guard(action, table, *args):
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_INSERT and table == "schema_migrations" else sqlite3.SQLITE_OK
        self.conn.set_authorizer(guard)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                apply_candidate(self.conn, applied_at=STAMP)
        finally:
            self.conn.set_authorizer(None)
        self.assertEqual(self.legacy_snapshot(), before)
        self.assertEqual(shape(self.conn), {})

    def test_missing_prior_receipt_is_not_repaired(self):
        with self.conn:
            self.conn.execute("DELETE FROM schema_migrations WHERE version=10")
        before = self.legacy_snapshot()
        with self.assertRaisesRegex(RuntimeError, "prior ledger"):
            apply_candidate(self.conn, applied_at=STAMP)
        self.assertEqual(self.legacy_snapshot(), before)
        self.assertEqual(shape(self.conn), {})

    def test_ledger_checksum_is_derived_from_declared_statements(self):
        import hashlib
        from app.database.studio_qa_registry_schema import _SQL

        actual = hashlib.sha256("\n\n".join(_SQL).encode("utf-8")).hexdigest()
        self.assertEqual(CANDIDATE.checksum, f"sha256:{actual}")

    def test_two_real_connections_install_exactly_once(self):
        import concurrent.futures
        import tempfile
        import threading
        from contextlib import closing
        from pathlib import Path

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "qa-registry.sqlite"
            with closing(sqlite3.connect(path)) as target:
                self.conn.backup(target)
            go = threading.Barrier(2)

            def contender():
                with closing(sqlite3.connect(path, timeout=5)) as conn:
                    conn.row_factory = sqlite3.Row
                    go.wait(timeout=5)
                    return apply_candidate(conn, applied_at=STAMP)

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(contender) for _ in range(2)]
                outcomes = sorted(f.result(timeout=10) for f in futures)

            self.assertEqual(outcomes, [False, True])
            with closing(sqlite3.connect(path)) as conn:
                self.assertEqual(base.sqlite_user_version(conn), 11)
                self.assertEqual(conn.execute(
                    "SELECT COUNT(*) FROM schema_migrations WHERE version = 11"
                ).fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT * FROM ordinary").fetchall(),
                                 [("job", "preserve")])

    def test_registry_requires_owner_and_credential_lane(self):
        self.assertTrue(apply_candidate(self.conn, applied_at=STAMP))
        for table, key in (("studio_qa_batches", "owner"),
                           ("studio_qa_credential_versions", "credential_lane")):
            fields = {r["name"]: r["notnull"] for r in self.conn.execute(
                f"PRAGMA table_info({table})"
            )}
            self.assertEqual(fields[key], 1)

    def test_claim_conflict_is_rejected_before_any_binding_is_changed(self):
        self.assertTrue(apply_candidate(self.conn, applied_at=STAMP))
        with self.conn:
            self.conn.execute("INSERT INTO studio_qa_batches VALUES ('o','lane',1)")
            self.conn.execute("INSERT INTO studio_qa_commands VALUES ('lane','a','1',NULL)")
            self.conn.execute("INSERT INTO studio_qa_commands VALUES ('lane','b','1',NULL)")
            self.conn.execute("UPDATE studio_qa_commands SET job_id='j' WHERE intent='a'")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "qa job binding immutable"):
            with self.conn:
                self.conn.execute("UPDATE studio_qa_commands SET job_id='j' WHERE intent='b'")
        actual = self.conn.execute("SELECT intent,job_id FROM studio_qa_commands ORDER BY intent")
        self.assertEqual([tuple(r) for r in actual], [("a", "j"), ("b", None)])
