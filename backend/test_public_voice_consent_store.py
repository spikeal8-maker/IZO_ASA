"""Durable public-voice claim arbitration on real SQLite files (synthetic only).

POLZA-PUBLIC-ASR-DURABLE-CLAIM-001. No production state, no FastAPI import, no
provider contact: every fixture is a temporary SQLite database with its own
connection factory, and the concurrency case uses two independent connections
and threads against one file.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest

from app.services import public_voice_consent_store as store

AUDIO = b"RIFF synthetic canonical wav bytes" * 8
AUDIO_DIGEST = hashlib.sha256(AUDIO).hexdigest()
BINDING = {"owner_user_id": "user-1", "session_id": "session-1",
           "audio_digest": AUDIO_DIGEST, "model": "ai-sage/gigaam-v3", "language": "ru"}


def binding(**overrides):
    return store.ConsentBinding(**{**BINDING, **overrides})


class Clock:
    def __init__(self):
        self.current = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)

    def __call__(self):
        return self.current

    def advance(self, seconds):
        self.current += timedelta(seconds=seconds)


class Harness:
    """One database file plus an injectable connection factory (restart-safe)."""

    def __init__(self, tmp_path, **settings):
        self.path = tmp_path / "claims.sqlite3"
        self.clock = Clock()
        seed = sqlite3.connect(str(self.path))
        try:
            assert store.initialize_schema(seed) is True
        finally:
            seed.close()
        self.store = self.fresh(**settings)

    def fresh(self, **settings):
        return store.PublicVoiceConsentStore(
            lambda: sqlite3.connect(str(self.path), timeout=30),
            settings=store.ConsentStoreSettings(**settings), clock=self.clock)

    def restart(self, **settings):
        self.store = self.fresh(**settings)

    def rows(self):
        conn = sqlite3.connect(str(self.path))
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute("SELECT * FROM public_voice_attempt_claims").fetchall()
        finally:
            conn.close()


def test_initialize_schema_is_explicit_and_idempotent(tmp_path):
    harness = Harness(tmp_path)
    conn = sqlite3.connect(str(harness.path))
    try:
        assert store.initialize_schema(conn) is False
        assert store.initialize_schema(conn) is False
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    finally:
        conn.close()
    assert "public_voice_attempt_claims" in names
    assert "phone_chat_requests" not in names and "schema_migrations" not in names


def test_live_path_never_creates_schema_implicitly(tmp_path):
    path = tmp_path / "untouched.sqlite3"
    live = store.PublicVoiceConsentStore(
        lambda: sqlite3.connect(str(path), timeout=30), clock=Clock())
    for call in (lambda: live.claim("pvc_x", binding()), lambda: live.issue(binding())):
        with pytest.raises(RuntimeError, match="^PUBLIC_VOICE_CONSENT_SCHEMA_MISSING$"):
            call()
    probe = sqlite3.connect(str(path))
    try:
        assert probe.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0
    finally:
        probe.close()


def test_exact_identity_claims_once_and_survives_restart(tmp_path):
    harness = Harness(tmp_path)
    challenge = harness.store.issue(binding())
    assert challenge.startswith("pvc_")
    harness.restart()
    assert harness.store.claim(challenge, binding()).won is True
    harness.restart()
    again = harness.store.claim(challenge, binding())
    assert again.state == store.STATE_CLAIMED and again.won is False


@pytest.mark.parametrize("field", ["owner_user_id", "session_id", "audio_digest", "model", "language"])
def test_mismatch_never_burns_the_pending_challenge(tmp_path, field):
    harness = Harness(tmp_path)
    challenge = harness.store.issue(binding())
    wrong_digest = hashlib.sha256(b"other").hexdigest() if field == "audio_digest" else "x"
    outcome = harness.store.claim(challenge, binding(**{field: wrong_digest}))
    assert (outcome.state, outcome.reason) == ("missing", "binding_mismatch")
    assert harness.store.claim(challenge, binding()).won is True


@pytest.mark.parametrize(("settle", "terminal"), [("complete", store.STATE_COMPLETED),
    ("fail", store.STATE_FAILED), ("mark_unknown", store.STATE_UNKNOWN)])
def test_no_replay_after_terminal_state(tmp_path, settle, terminal):
    harness = Harness(tmp_path)
    challenge = harness.store.issue(binding())
    assert harness.store.claim(challenge, binding()).won is True
    assert getattr(harness.store, settle)(challenge).state == terminal
    harness.restart()
    assert harness.store.claim(challenge, binding()).state == terminal
    assert getattr(harness.store, settle)(challenge).state == terminal


def test_expired_challenge_is_denied_and_never_claims(tmp_path):
    harness = Harness(tmp_path, ttl_seconds=30)
    challenge = harness.store.issue(binding())
    harness.clock.advance(31)
    assert harness.store.claim(challenge, binding()).reason == "expired"
    harness.restart()
    assert harness.store.claim(challenge, binding()).reason == "expired"


def test_concurrent_two_connections_and_threads_at_most_one_claim(tmp_path):
    harness = Harness(tmp_path)
    challenge = harness.store.issue(binding())
    barrier, results, lock = threading.Barrier(2), [], threading.Lock()

    def worker():
        independent = store.PublicVoiceConsentStore(
            lambda: sqlite3.connect(str(harness.path), timeout=30), clock=harness.clock)
        barrier.wait()
        with lock:
            results.append(independent.claim(challenge, binding()))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert len(results) == 2
    assert sum(1 for item in results if item.won) == 1, results


def test_reopen_after_committed_claim_blocks_second_sender(tmp_path):
    harness = Harness(tmp_path)
    challenge = harness.store.issue(binding())
    assert harness.fresh().claim(challenge, binding()).won is True
    second = harness.fresh().claim(challenge, binding())
    assert second.state == store.STATE_CLAIMED and second.won is False
    assert harness.fresh().prune() == 0


def test_outstanding_challenges_are_bounded(tmp_path):
    harness = Harness(tmp_path, max_live_challenges=3, max_challenges_per_owner=2)
    first, second, third = (harness.store.issue(binding()) for _ in range(3))
    assert harness.store.claim(first, binding()).state == "missing"
    assert harness.store.claim(second, binding()).won is True and harness.store.claim(third, binding()).won is True
    assert len(harness.rows()) == 2
    with pytest.raises(RuntimeError, match="PUBLIC_VOICE_CONSENT_CAPACITY"):
        harness.store.issue(binding())
    assert harness.store.claim(second, binding()).state == store.STATE_CLAIMED


@pytest.mark.parametrize(("settings", "settle"), [({}, "complete"), ({"ttl_seconds": 10}, "expire")])
def test_prune_removes_spent_or_expired_rows_and_denies_forever(tmp_path, settings, settle):
    harness = Harness(tmp_path, **settings)
    challenge = harness.store.issue(binding())
    if settle == "complete":
        assert harness.store.claim(challenge, binding()).won is True
        assert harness.store.complete(challenge).state == store.STATE_COMPLETED
        assert harness.store.prune() == 0
        harness.clock.advance(901)
    else:
        harness.clock.advance(11)
    assert harness.store.prune() == 1 and harness.rows() == []
    harness.restart()
    assert harness.store.claim(challenge, binding()).state == "missing" and harness.store.prune() == 0


@pytest.mark.parametrize("bad", ["", "not-the-id", "x" * 64])
def test_malformed_challenge_denies_without_burning(tmp_path, bad):
    harness = Harness(tmp_path)
    challenge = harness.store.issue(binding())
    assert harness.store.claim(bad, binding()).state == "missing"
    assert harness.store.claim(challenge, binding()).won is True


def test_invalid_binding_fails_closed(tmp_path):
    harness = Harness(tmp_path)
    with pytest.raises(ValueError, match="CONSENT_BINDING_INVALID"):
        harness.store.claim("pvc_x", binding(audio_digest=""))
    with pytest.raises(ValueError, match="CONSENT_BINDING_INVALID field=owner_user_id"):
        harness.store.issue(binding(owner_user_id="   "))
    with pytest.raises(ValueError, match="field=audio_digest"):
        harness.store.issue(binding(audio_digest="A" * 64))


def test_stored_state_contains_only_digests_and_no_secrets(tmp_path):
    harness = Harness(tmp_path)
    challenge = harness.store.issue(binding())
    raw = harness.path.read_bytes()
    assert challenge.encode() not in raw and AUDIO not in raw and b"pza_" not in raw
    row = harness.rows()[0]
    assert row["challenge_digest"] == hashlib.sha256(challenge.encode()).hexdigest() and row["audio_digest"] == AUDIO_DIGEST
    assert row["state"] == store.STATE_PENDING and (row["owner_user_id"], row["session_id"]) == ("user-1", "session-1")
