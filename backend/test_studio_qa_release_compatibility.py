from contextlib import closing
from pathlib import Path
import tempfile
import sqlite3
import unittest
from app.database import migrations as m
from test_studio_qa_registry_migration import STAMP, apply_candidate
from app.database.studio_qa_compatibility import verify_studio_qa_release_boundary as preflight, verify_managed_schema_for_candidate as managed
from app.database.studio_qa_compatibility import ensure_compatible_migration_ledger as init_ledger

class Preflight(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path=Path(d.name)/"qa-copy.sqlite"
        self.conn=sqlite3.connect(self.path)
        self.conn.row_factory=sqlite3.Row
        self.addCleanup(self.conn.close)
        with self.conn:
            m.ensure_migration_ledger(self.conn,supported_version=10)
            m.record_applied_migration(self.conn,m.PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION,applied_at=STAMP)
            self.conn.execute("CREATE TABLE ordinary(text TEXT)")
            self.conn.execute("INSERT INTO ordinary VALUES('preserve')")
    def verify_readonly(self, expected=None, denial=None):
        before=self.path.read_bytes()
        with closing(sqlite3.connect(self.path.as_uri()+"?mode=ro",uri=True)) as ro:
            if denial:
                with self.assertRaisesRegex(RuntimeError,denial):
                    preflight(ro)
            else:
                self.assertEqual(preflight(ro),expected)
            self.assertEqual(ro.execute("SELECT text FROM ordinary").fetchone()[0],"preserve")
        self.assertEqual(self.path.read_bytes(),before)
    def test_exact_v10_and_v11_open_readonly(self):
        self.verify_readonly(10)
        self.assertTrue(apply_candidate(self.conn,applied_at=STAMP))
        self.verify_readonly(11)
    def test_partial_v10_rejected_without_adoption(self):
        with self.conn:
            self.conn.execute("CREATE TABLE studio_qa_imitation(id TEXT)")
        self.verify_readonly(denial="partial")
    def test_spoofed_pragma_rejected_before_registry_use(self):
        self.conn.execute("PRAGMA user_version=11")
        self.verify_readonly(denial="differs")
    def test_correct_version_with_incomplete_registry_is_not_ready(self):
        self.assertTrue(apply_candidate(self.conn,applied_at=STAMP))
        with self.conn:
            self.conn.execute("DROP TRIGGER studio_qa_offer_ref_delete")
        self.verify_readonly(denial="shape differs")

    def test_wal_ledger_and_shapes_share_snapshot_across_activation(self):
        self.assertEqual(self.conn.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
        with closing(sqlite3.connect(self.path.as_uri()+"?mode=ro",uri=True)) as ro:
            phases=[]
            def activate_between_reads(sql):
                if sql == "SELECT MAX(version) FROM schema_migrations" and not phases:
                    phases.append(apply_candidate(self.conn,applied_at=STAMP))
            ro.set_trace_callback(activate_between_reads)
            self.assertEqual(preflight(ro),10)
            self.assertEqual(phases,[True])
            self.assertFalse(ro.in_transaction)
            self.assertEqual(preflight(ro),11)
            self.assertFalse(ro.in_transaction)
    def test_caller_transaction_remains_open_on_error(self):
        self.conn.execute("BEGIN")
        self.conn.execute("INSERT INTO ordinary VALUES('caller-pending')")
        self.conn.execute("PRAGMA user_version=11")
        with self.assertRaisesRegex(RuntimeError,"differs"):
            preflight(self.conn)
        self.assertTrue(self.conn.in_transaction)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM ordinary").fetchone()[0],2)
        self.conn.rollback()
        self.verify_readonly(10)

    def test_release_assertion_still_blocks_v11_on_the_previous_identity(self):
        self.assertTrue(apply_candidate(self.conn,applied_at=STAMP))
        touched=[]
        def check(identity, version):
            touched.append((identity,version))
            if not 1<=version<=identity:
                raise RuntimeError("manifest incompatible")
        with closing(sqlite3.connect(self.path.as_uri()+"?mode=ro",uri=True)) as ro:
            with self.assertRaisesRegex(RuntimeError,"manifest incompatible"):
                managed(ro,10,check)
            self.assertEqual(managed(ro,11,check),11)
            self.assertEqual(touched,[(10,11),(11,11)])
    def test_existing_managed_older_versions_keep_the_existing_release_gate(self):
        with closing(sqlite3.connect(":memory:")) as old:
            old.execute("PRAGMA user_version=9")
            called=[]
            self.assertEqual(managed(old,11,lambda i,v:called.append((i,v))),9)
            self.assertEqual(called,[(11,9)])

    def test_candidate_init_ledger_accepts_v10_and_v11_without_activating_or_rewriting(self):
        with self.conn:
            init_ledger(self.conn)
        self.assertEqual(self.conn.execute("PRAGMA user_version").fetchone()[0],10)
        self.assertIsNone(self.conn.execute("SELECT 1 FROM sqlite_master WHERE name='studio_qa_batches'").fetchone())
        self.assertTrue(apply_candidate(self.conn,applied_at=STAMP))
        before=self.path.read_bytes()
        with self.conn:
            init_ledger(self.conn)
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM studio_qa_batches").fetchone()[0],0)

    def test_candidate_init_guard_rejects_bad_11_before_any_dml(self):
        self.assertTrue(apply_candidate(self.conn,applied_at=STAMP))
        with self.conn:
            self.conn.execute("DROP TRIGGER studio_qa_offer_ref_delete")
        statements=[]
        self.conn.set_trace_callback(statements.append)
        with self.assertRaisesRegex(RuntimeError,"registry shape differs"):
            init_ledger(self.conn)
        self.assertFalse(any(x.lstrip().upper().startswith(("CREATE","ALTER","UPDATE","DELETE","INSERT")) for x in statements))
