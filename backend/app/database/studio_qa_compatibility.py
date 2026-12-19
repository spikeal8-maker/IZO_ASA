"""Compatibility-only boot read gate; never applies a migration."""
from contextlib import closing
from app.database.migrations import (
    PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION, STUDIO_QA_REGISTRY_MIGRATION,
    ensure_migration_ledger, sqlite_user_version,
)
from app.database.studio_qa_registry_schema import _EXPECTED, shape

_PRIOR = PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION
_V11 = STUDIO_QA_REGISTRY_MIGRATION
_REGISTRY = (_V11.version, _V11.name, _V11.checksum)

def verify_existing_managed_db(connect, identity, assertion):
    if identity.managed:
        with closing(connect()) as conn:
            verify_managed_schema_for_candidate(conn, identity, assertion)

def ensure_compatible_migration_ledger(conn):
    """Never creates the reserved registry; validate a present v11 before bootstrap."""
    if sqlite_user_version(conn) in (10, _V11.version):
        verify_studio_qa_release_boundary(conn)
    ensure_migration_ledger(conn, supported_version=_V11.version)

def verify_managed_schema_for_candidate(conn, identity, legacy_assertion):
    """Compose with the unchanged release manifest assertion in the same snapshot."""
    def check():
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        legacy_assertion(identity, version)
        if version in (10, 11):
            return _verify_snapshot(conn)
        return version
    return _in_snapshot(conn, check)

def _in_snapshot(conn, check):
    if conn.in_transaction:
        return check()
    conn.execute("BEGIN")
    try:
        return check()
    finally:
        conn.rollback()

def verify_studio_qa_release_boundary(conn):
    """Check one coherent read snapshot, preserving a transaction owned by the caller."""
    return _in_snapshot(conn, lambda: _verify_snapshot(conn))

def _verify_snapshot(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version not in (10, 11):
        raise RuntimeError("unexpected schema for QA compatibility release")
    upper = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    if upper != version:
        raise RuntimeError("PRAGMA differs from migration ledger")
    prior = conn.execute("SELECT name, checksum FROM schema_migrations WHERE version=10").fetchone()
    if not prior or tuple(prior) != (_PRIOR.name, _PRIOR.checksum):
        raise RuntimeError("v10 ledger receipt differs")
    objects = shape(conn)
    if version == 10:
        if objects:
            raise RuntimeError("partial QA objects on v10")
    else:
        receipt = conn.execute("SELECT version,name,checksum FROM schema_migrations WHERE version=11").fetchone()
        if not receipt or tuple(receipt) != _REGISTRY or objects != _EXPECTED:
            raise RuntimeError("v11 receipt or registry shape differs")
    return version
