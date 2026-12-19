"""Additive, versioned SQLite schema for bounded Studio QA. No connection or startup side effects."""
from __future__ import annotations

import re
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_qa_batches (
  owner TEXT NOT NULL PRIMARY KEY, credential_lane TEXT UNIQUE NOT NULL, enabled INTEGER NOT NULL,
  CHECK(enabled IN (0, 1))
);

CREATE TABLE IF NOT EXISTS studio_qa_commands (
  credential_lane TEXT NOT NULL, intent TEXT NOT NULL, upper_rub TEXT NOT NULL,
  job_id TEXT UNIQUE,
  PRIMARY KEY (credential_lane, intent)
);

CREATE TRIGGER IF NOT EXISTS studio_qa_no_enrollment_replace
BEFORE INSERT ON studio_qa_batches
WHEN EXISTS(SELECT 1 FROM studio_qa_batches WHERE owner=NEW.owner OR credential_lane=NEW.credential_lane)
BEGIN SELECT RAISE(ABORT, 'qa enrollment cannot be replaced'); END;

CREATE TRIGGER IF NOT EXISTS studio_qa_no_enrollment_delete
BEFORE DELETE ON studio_qa_batches
BEGIN SELECT RAISE(ABORT, 'qa enrollment must be disarmed, not removed'); END;

CREATE TRIGGER IF NOT EXISTS studio_qa_no_enrollment_rebind
BEFORE UPDATE OF owner, credential_lane ON studio_qa_batches
WHEN OLD.owner IS NOT NEW.owner OR OLD.credential_lane IS NOT NEW.credential_lane
BEGIN SELECT RAISE(ABORT, 'qa owner and lane immutable'); END;

CREATE TRIGGER IF NOT EXISTS studio_qa_no_rearm
BEFORE UPDATE OF enabled ON studio_qa_batches
WHEN OLD.enabled=0 AND NEW.enabled=1
BEGIN SELECT RAISE(ABORT, 'qa disarm is final'); END;

CREATE TRIGGER IF NOT EXISTS studio_qa_seal_commands
BEFORE INSERT ON studio_qa_commands
WHEN NOT EXISTS(SELECT 1 FROM studio_qa_batches WHERE credential_lane=NEW.credential_lane AND enabled=1)
 OR (SELECT COUNT(*) FROM studio_qa_commands WHERE credential_lane=NEW.credential_lane)>=7
 OR (NEW.job_id IS NOT NULL AND EXISTS(SELECT 1 FROM studio_qa_commands WHERE job_id=NEW.job_id))
 OR EXISTS(SELECT 1 FROM studio_qa_commands WHERE credential_lane=NEW.credential_lane AND intent=NEW.intent)
BEGIN SELECT RAISE(ABORT, 'qa command scope sealed'); END;

CREATE TRIGGER IF NOT EXISTS studio_qa_no_command_delete
BEFORE DELETE ON studio_qa_commands
BEGIN SELECT RAISE(ABORT, 'qa command history is retained'); END;

CREATE TRIGGER IF NOT EXISTS studio_qa_immutable_command
BEFORE UPDATE OF credential_lane, intent, upper_rub ON studio_qa_commands
WHEN OLD.credential_lane IS NOT NEW.credential_lane OR OLD.intent IS NOT NEW.intent OR OLD.upper_rub IS NOT NEW.upper_rub
BEGIN SELECT RAISE(ABORT, 'qa command identity and bound immutable'); END;

CREATE TRIGGER IF NOT EXISTS studio_qa_no_claim_reassign
BEFORE UPDATE OF job_id ON studio_qa_commands
WHEN (OLD.job_id IS NOT NULL AND NEW.job_id IS NOT OLD.job_id) OR
  (NEW.job_id IS NOT NULL AND EXISTS (
    SELECT 1 FROM studio_qa_commands c WHERE c.job_id=NEW.job_id
    AND (c.credential_lane IS NOT OLD.credential_lane OR c.intent IS NOT OLD.intent)
  ))
BEGIN SELECT RAISE(ABORT, 'qa job binding immutable'); END;

CREATE TABLE studio_qa_credential_versions (
    credential_lane TEXT NOT NULL PRIMARY KEY,
    secret_version TEXT NOT NULL UNIQUE
);

CREATE TRIGGER studio_qa_version_insert
BEFORE INSERT ON studio_qa_credential_versions
WHEN NOT EXISTS (SELECT 1 FROM studio_qa_batches WHERE credential_lane=NEW.credential_lane AND enabled=1)
 OR EXISTS (SELECT 1 FROM studio_qa_commands WHERE credential_lane=NEW.credential_lane AND job_id IS NOT NULL)
 OR EXISTS (SELECT 1 FROM studio_qa_credential_versions WHERE credential_lane=NEW.credential_lane OR secret_version=NEW.secret_version)
BEGIN SELECT RAISE(ABORT, 'QA credential version already used or enrollment inactive'); END;

CREATE TRIGGER studio_qa_version_update
BEFORE UPDATE ON studio_qa_credential_versions
BEGIN SELECT RAISE(ABORT, 'QA credential version immutable'); END;

CREATE TRIGGER studio_qa_version_delete
BEFORE DELETE ON studio_qa_credential_versions
BEGIN SELECT RAISE(ABORT, 'QA credential version immutable'); END;

CREATE TABLE studio_qa_offer_refs (
 credential_lane TEXT NOT NULL, intent TEXT NOT NULL, model TEXT NOT NULL, quote TEXT NOT NULL,
 PRIMARY KEY (credential_lane,intent)
);

CREATE TRIGGER studio_qa_offer_ref_insert
BEFORE INSERT ON studio_qa_offer_refs
WHEN NOT EXISTS (
 SELECT 1 FROM studio_qa_commands c JOIN studio_qa_batches b USING(credential_lane)
 WHERE c.credential_lane=NEW.credential_lane AND c.intent=NEW.intent AND b.enabled=1
) OR EXISTS (SELECT 1 FROM studio_qa_offer_refs WHERE credential_lane=NEW.credential_lane AND intent=NEW.intent)
OR EXISTS (SELECT 1 FROM studio_qa_commands WHERE credential_lane=NEW.credential_lane AND job_id IS NOT NULL)
BEGIN SELECT RAISE(ABORT,'QA offer reference cannot be added or replaced'); END;

CREATE TRIGGER studio_qa_offer_ref_update BEFORE UPDATE ON studio_qa_offer_refs
BEGIN SELECT RAISE(ABORT,'QA offer reference immutable'); END;

CREATE TRIGGER studio_qa_offer_ref_delete BEFORE DELETE ON studio_qa_offer_refs
BEGIN SELECT RAISE(ABORT,'QA offer reference immutable'); END;
"""


def statements(content):
    pending=""
    for line in content.splitlines(keepends=True):
        pending+=line
        if sqlite3.complete_statement(pending):
            yield pending.strip()
            pending=""
    if pending.strip():
        raise ValueError("incomplete registry SQL")

_SQL=tuple(statements(SCHEMA))
_NAME=re.compile(r"^CREATE\s+(TABLE|TRIGGER)\s+(?:IF NOT EXISTS\s+)?(studio_qa_[a-z0-9_]+)\b",re.I)
def signature(sql):
    return " ".join(re.sub(r"\bIF NOT EXISTS\b","",sql.strip().rstrip(";"),flags=re.I).split())

_EXPECTED={m.group(2):(m.group(1).lower(),signature(s)) for s in _SQL if (m:=_NAME.match(s))}
assert len(_EXPECTED)==len(_SQL)

def shape(conn):
    return {name: (kind, signature(sql)) for name, kind, sql in conn.execute(
        "SELECT name,type,sql FROM sqlite_master WHERE name GLOB 'studio_qa_*'")}


def apply(conn: sqlite3.Connection, *, ledger_version, ensure_ledger, record, migration, previous, applied_at: str) -> bool:
    """All registry objects and the ledger move together, or neither moves."""
    if conn.in_transaction:
        raise RuntimeError("migration requires a clean connection")
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = ledger_version(conn)
        if version not in (previous.version, migration.version):
            raise RuntimeError("unexpected database version")
        ensure_ledger(conn, supported_version=migration.version)
        old = conn.execute("SELECT name,checksum FROM schema_migrations WHERE version=?", (previous.version,)).fetchone()
        if old is None or tuple(old) != (previous.name, previous.checksum):
            raise RuntimeError("prior ledger receipt is missing or changed")
        found = shape(conn)
        current = conn.execute("SELECT name,checksum FROM schema_migrations WHERE version=?", (migration.version,)).fetchone()
        if version == migration.version:
            if found != _EXPECTED or current is None or tuple(current) != (migration.name, migration.checksum):
                raise RuntimeError("existing migration is inconsistent")
            conn.commit()
            return False
        if current is not None or found:
            raise RuntimeError("partial registry cannot be adopted")
        for command in _SQL:
            conn.execute(command)
        if shape(conn) != _EXPECTED:
            raise RuntimeError("registry readback differs")
        if not record(conn, migration, applied_at=applied_at):
            raise RuntimeError("no new migration receipt")
        if ledger_version(conn) != migration.version:
            raise RuntimeError("new version not recorded")
        conn.commit()
        return True
    except BaseException:
        conn.rollback()
        raise
