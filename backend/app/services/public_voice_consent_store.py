"""Durable one-use voice attempts using one committed SQLite write lock.
Only challenge/audio digests and bounded metadata persist; no media or keys.
Live requests never create schema; only explicit initialization can do so.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

STATE_PENDING = "pending"
STATE_CLAIMED = "claimed"
STATE_COMPLETED = "completed"
STATE_FAILED = "failed"
STATE_UNKNOWN = "unknown"
_TERMINAL_STATES = (STATE_COMPLETED, STATE_FAILED, STATE_UNKNOWN)
_CHALLENGE_PREFIX = "pvc_"
_CHALLENGE_TOKEN_BYTES = 24
_ID_LENGTH = 64
_CREATE_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS public_voice_attempt_claims ("
    "challenge_digest TEXT PRIMARY KEY, owner_user_id TEXT NOT NULL, "
    "session_id TEXT NOT NULL, audio_digest TEXT NOT NULL, model TEXT NOT NULL, "
    "language TEXT NOT NULL, state TEXT NOT NULL, expires_at TEXT NOT NULL, "
    "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
)
_CREATE_INDEX_SQL = ("CREATE INDEX IF NOT EXISTS public_voice_attempt_claims_owner_created "
                     "ON public_voice_attempt_claims (owner_user_id, created_at)")
_SCHEMA_CHECK_SQL = ("SELECT 1 FROM sqlite_master WHERE type='table' "
                     "AND name='public_voice_attempt_claims'")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def upload_digest(audio: bytes) -> str:
    """Canonical digest of the exact bounded upload bytes; audio is never stored."""
    return hashlib.sha256(bytes(audio)).hexdigest()


def _challenge_digest(challenge_id: str) -> str:
    """SHA-256 of the opaque ID; the raw token exists only in the client."""
    if not isinstance(challenge_id, str) or not challenge_id:
        raise ValueError("CONSENT_CHALLENGE_INVALID")
    return hashlib.sha256(challenge_id.encode("utf-8")).hexdigest()


def initialize_schema(conn: sqlite3.Connection) -> bool:
    """Bounded, idempotent, explicit DDL helper; live paths never call implicitly."""
    existing = conn.execute(_SCHEMA_CHECK_SQL).fetchone()
    conn.execute("BEGIN IMMEDIATE")
    try:
        if existing is not None:
            conn.commit()
            return False
        conn.execute(_CREATE_TABLE_SQL)
        conn.execute(_CREATE_INDEX_SQL)
        conn.commit()
        return True
    except BaseException:
        conn.rollback()
        raise


@dataclass(frozen=True)
class ConsentBinding:
    owner_user_id: str
    session_id: str
    audio_digest: str
    model: str
    language: str


@dataclass(frozen=True)
class ConsentStoreSettings:
    ttl_seconds: float = 120.0
    max_live_challenges: int = 1024
    max_challenges_per_owner: int = 8


@dataclass(frozen=True)
class ClaimOutcome:
    state: str
    reason: str
    won: bool = False


class PublicVoiceConsentStore:
    """Durable one-use claim store; each method commits its own connection."""

    def __init__(self, connect: Callable[[], sqlite3.Connection], *,
                 settings: ConsentStoreSettings | None = None,
                 clock: Callable[[], datetime] = _utc_now) -> None:
        if not callable(connect):
            raise ValueError("CONSENT_CONNECT_REQUIRED")
        self._connect = connect
        self._settings = settings or ConsentStoreSettings()
        self._clock = clock

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """One BEGIN IMMEDIATE write transaction; commit on success, else rollback."""
        conn = self._connect()
        try:
            if conn.execute(_SCHEMA_CHECK_SQL).fetchone() is None:
                raise RuntimeError("PUBLIC_VOICE_CONSENT_SCHEMA_MISSING")
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
        except BaseException:
            conn.close()
            raise
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def issue(self, binding: ConsentBinding) -> str:
        """Create one bounded pending challenge; the ID is server-only and opaque."""
        now = self._clock()
        self._validate_binding(binding)
        ttl = float(self._settings.ttl_seconds)
        if ttl <= 0:
            raise ValueError("CONSENT_TTL_INVALID")
        challenge_id = _CHALLENGE_PREFIX + secrets.token_urlsafe(_CHALLENGE_TOKEN_BYTES)
        with self._write() as conn:
            self._enforce_bounds(conn, binding.owner_user_id, now)
            conn.execute(
                "INSERT INTO public_voice_attempt_claims (challenge_digest, "
                "owner_user_id, session_id, audio_digest, model, language, "
                "state, expires_at, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (_challenge_digest(challenge_id), binding.owner_user_id, binding.session_id,
                 binding.audio_digest, binding.model, binding.language, STATE_PENDING,
                 (now + timedelta(seconds=ttl)).isoformat(), now.isoformat(), now.isoformat()),
            )
        return challenge_id

    def claim(self, challenge_id: str, binding: ConsentBinding) -> ClaimOutcome:
        """Atomically compare-and-set pending -> claimed; ``won`` grants the single send."""
        self._validate_binding(binding)
        now = self._clock()
        try:
            digest = _challenge_digest(challenge_id)
        except ValueError:
            return ClaimOutcome("missing", "invalid_challenge")
        with self._write() as conn:
            row = conn.execute(
                "SELECT owner_user_id, session_id, audio_digest, model, "
                "language, state, expires_at FROM public_voice_attempt_claims "
                "WHERE challenge_digest = ?", (digest,),
            ).fetchone()
            if row is None:
                return ClaimOutcome("missing", "unknown")
            bound = (binding.owner_user_id, binding.session_id, binding.audio_digest,
                     binding.model, binding.language)
            stored = tuple(str(row[name]) for name in
                           ("owner_user_id", "session_id", "audio_digest", "model", "language"))
            if bound != stored:
                # A bad or cross-owner binding must not consume the attempt.
                return ClaimOutcome("missing", "binding_mismatch")
            state = str(row["state"])
            if state == STATE_PENDING:
                if _parse_utc(str(row["expires_at"])) <= now:
                    return ClaimOutcome(state, "expired")
                updated = conn.execute(
                    "UPDATE public_voice_attempt_claims SET state=?, "
                    "updated_at=? WHERE challenge_digest=? AND state=?",
                    (STATE_CLAIMED, now.isoformat(), digest, STATE_PENDING),
                )
                if updated.rowcount != 1:
                    return ClaimOutcome(state, "lost_race")
                return ClaimOutcome(STATE_CLAIMED, "claimed", won=True)
            return ClaimOutcome(state, state)

    def complete(self, challenge_id: str) -> ClaimOutcome:
        return self._transition(challenge_id, STATE_COMPLETED)

    def fail(self, challenge_id: str) -> ClaimOutcome:
        return self._transition(challenge_id, STATE_FAILED)

    def mark_unknown(self, challenge_id: str) -> ClaimOutcome:
        """Timeout/ambiguous/crashed outcome: never retried, never reused."""
        return self._transition(challenge_id, STATE_UNKNOWN)

    def _transition(self, challenge_id: str, target: str) -> ClaimOutcome:
        now = self._clock()
        try:
            digest = _challenge_digest(challenge_id)
        except ValueError:
            return ClaimOutcome("missing", "invalid_challenge")
        with self._write() as conn:
            row = conn.execute(
                "SELECT state FROM public_voice_attempt_claims "
                "WHERE challenge_digest=?", (digest,),
            ).fetchone()
            if row is None:
                return ClaimOutcome("missing", "unknown")
            current = str(row["state"])
            if current != STATE_CLAIMED:
                return ClaimOutcome(current, current)
            updated = conn.execute(
                "UPDATE public_voice_attempt_claims SET state=?, updated_at=? "
                "WHERE challenge_digest=? AND state=?",
                (target, now.isoformat(), digest, current),
            )
            if updated.rowcount != 1:
                return ClaimOutcome(current, "lost_race")
            return ClaimOutcome(target, target)

    def prune(self) -> int:
        with self._write() as conn:
            return self._prune(conn, self._clock())

    @staticmethod
    def _prune(conn: sqlite3.Connection, now: datetime) -> int:
        # Keep active/finished decisions through the whole provider timeout window.
        return conn.execute(
            "DELETE FROM public_voice_attempt_claims WHERE (state=? AND expires_at<=?) "
            "OR (state<>? AND updated_at<=?)",
            (STATE_PENDING, now.isoformat(), STATE_PENDING, (now-timedelta(minutes=15)).isoformat()),
        ).rowcount

    @staticmethod
    def _validate_binding(binding: ConsentBinding) -> None:
        for name, value in (("owner_user_id", binding.owner_user_id),
                            ("session_id", binding.session_id),
                            ("audio_digest", binding.audio_digest),
                            ("model", binding.model), ("language", binding.language)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"CONSENT_BINDING_INVALID field={name}")
        digest = binding.audio_digest
        if len(digest) != _ID_LENGTH or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("CONSENT_BINDING_INVALID field=audio_digest")

    def _enforce_bounds(self, conn: sqlite3.Connection, owner: str, now: datetime) -> None:
        self._prune(conn, now)
        scopes = (("owner_user_id=?", (owner,), self._settings.max_challenges_per_owner),
                  ("1=1", (), self._settings.max_live_challenges))
        for where, args, maximum in scopes:
            table = "public_voice_attempt_claims"
            excess = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", args).fetchone()[0] + 1 - max(1, int(maximum))
            if excess > 0 and conn.execute(
                f"DELETE FROM {table} WHERE challenge_digest IN (SELECT challenge_digest FROM {table} "
                f"WHERE ({where}) AND state=? ORDER BY created_at, rowid LIMIT ?)",
                (*args, STATE_PENDING, excess),
            ).rowcount != excess:
                raise RuntimeError("PUBLIC_VOICE_CONSENT_CAPACITY")
