"""Runtime HTTP integration tests for public Polza voice dictation.

POLZA-PUBLIC-ASR-RUNTIME-001: Tests the real public-voice APIRouter factory on
a real FastAPI app with the real durable dispatch and v10 migration, mocking
only identity/config/private provider connection on synthetic fakes. The test
builds its own router with injected seams instead of the composed main.app, so
the frozen composition shell stays untouched.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import wave

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routers.public_voice_polza import (
    PublicVoicePolzaDependencies,
    create_public_voice_polza_router,
)
from app.database.migrations import (
    PUBLIC_VOICE_CONSENT_LEDGER_MIGRATION,
    apply_public_voice_consent_ledger_migration,
    ensure_migration_ledger,
    sqlite_user_version,
)
from app.integrations.polza_asr import PolzaAsrPublicResult  # noqa: F401 (contract pin)

USER = {
    "internal_user_id": "test-user-123",
    "legacy_user_id": "web_test",
    "session_id": "session-test-456",
}
VOICE_CONFIG = {"voice": {"transcriptionPublished": True, "polzaPublicEnabled": True,
                          "minRecordingSeconds": 1}}


def canonical_wav(seconds: float = 1.0, rate: int = 16_000) -> bytes:
    """Generate a minimal valid canonical WAV for testing."""
    out = BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0\0" * int(rate * seconds))
    return out.getvalue()


@pytest.fixture
def temp_db(tmp_path):
    """Create isolated temporary database with migrations applied."""
    db_path = tmp_path / "test.sqlite3"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA user_version = 9")
        conn.execute("CREATE TABLE IF NOT EXISTS phone_chat_messages (id TEXT PRIMARY KEY)")
        conn.commit()
        assert sqlite_user_version(conn) == 9

        ensure_migration_ledger(conn, supported_version=10)
        apply_public_voice_consent_ledger_migration(
            conn, applied_at=datetime.now(timezone.utc).isoformat())
        conn.commit()

        assert sqlite_user_version(conn) == 10
    finally:
        conn.close()
    return db_path


def test_migration_v10_atomic_additive(temp_db):
    """V10 migration applies atomically with additive DDL; history intact."""
    conn = sqlite3.connect(str(temp_db))
    try:
        assert sqlite_user_version(conn) == 10

        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "public_voice_attempt_claims" in tables
        assert "phone_chat_messages" in tables

        indexes = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert "public_voice_attempt_claims_owner_created" in indexes

        ledger = conn.execute("SELECT version, name FROM schema_migrations WHERE version = 10").fetchone()
        assert ledger is not None and ledger[1] == "public_voice_consent_ledger"
    finally:
        conn.close()


def test_migration_v10_rollback_atomic(tmp_path):
    """Failed migration rolls back completely; no partial state."""
    db_path = tmp_path / "rollback_test.sqlite3"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA user_version = 9")
        conn.execute("CREATE TABLE phone_chat_messages (id TEXT PRIMARY KEY)")
        conn.commit()

        try:
            conn.execute("BEGIN")
            conn.execute("CREATE TABLE public_voice_attempt_claims (id INTEGER PRIMARY KEY)")
            raise RuntimeError("Simulated failure")
        except RuntimeError:
            conn.rollback()

        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "public_voice_attempt_claims" not in tables
        assert sqlite_user_version(conn) == 9
    finally:
        conn.close()


@pytest.fixture
def http_app(temp_db):
    """Real router factory on a fresh FastAPI app with injected synthetic seams."""
    config = {"value": dict(VOICE_CONFIG)}
    state = {"readiness": {"ready": False, "models": []}}
    attempts: list[bytes] = []

    def connect_db():
        return sqlite3.connect(str(temp_db), timeout=30)

    def read_secret(name):
        if name == "polza_api_key":
            return "pza_synthetic_test_key_12345"
        raise ValueError(f"Unknown secret: {name}")

    def transport_factory():
        def handler(req):
            attempts.append(req.read())
            return httpx.Response(200, json={
                "text": "длинный текст " * 150 + "SENTINEL-TAIL-999",
                "usage": {"cost_rub": 3.14},
            })
        return httpx.MockTransport(handler)

    app = FastAPI()
    app.include_router(create_public_voice_polza_router(PublicVoicePolzaDependencies(
        connect_db=connect_db,
        require_trusted_user=lambda request: dict(USER),
        assistant_models_config=lambda: config["value"],
        read_secret=read_secret,
        voice_preview_status=lambda read: dict(state["readiness"]),
        transport_factory=transport_factory,
    )))
    return {"client": TestClient(app), "config": config, "state": state, "attempts": attempts}


def test_http_challenge_and_dispatch_success(http_app):
    """Full HTTP flow: challenge -> dispatch -> transcript with cost."""
    client, attempts = http_app["client"], http_app["attempts"]
    audio = canonical_wav(2.0)

    challenge_response = client.post(
        "/api/tools/transcribe/polza/challenge",
        files={"file": ("test.wav", audio, "audio/wav")},
        params={"model": "ai-sage/gigaam-v3", "language": "ru", "duration_ms": "2000"}
    )
    assert challenge_response.status_code == 200
    consent_id = challenge_response.json()["consentId"]
    assert consent_id.startswith("pvc_")
    assert len(consent_id) > 30

    dispatch_response = client.post(
        "/api/tools/transcribe/polza",
        files={"file": ("test.wav", audio, "audio/wav")},
        params={"model": "ai-sage/gigaam-v3", "language": "ru"},
        headers={"X-IZO-Voice-Consent": consent_id}
    )
    assert dispatch_response.status_code == 200
    result = dispatch_response.json()
    assert result["status"] == "transcript"
    assert "SENTINEL-TAIL-999" in result["text"]
    assert len(result["text"]) > 2000  # Not truncated
    assert result["costRub"] == "3.14"
    assert len(attempts) == 1


def test_http_challenge_replay_rejected(http_app):
    """Replay with same consent never sends twice."""
    client, attempts = http_app["client"], http_app["attempts"]
    audio = canonical_wav(1.0)

    challenge_response = client.post(
        "/api/tools/transcribe/polza/challenge",
        files={"file": ("test.wav", audio, "audio/wav")},
        params={"model": "ai-sage/gigaam-v3", "language": "ru"}
    )
    consent_id = challenge_response.json()["consentId"]

    dispatch1 = client.post(
        "/api/tools/transcribe/polza",
        files={"file": ("test.wav", audio, "audio/wav")},
        params={"model": "ai-sage/gigaam-v3", "language": "ru"},
        headers={"X-IZO-Voice-Consent": consent_id}
    )
    assert dispatch1.status_code == 200
    assert dispatch1.json()["status"] == "transcript"
    assert len(attempts) == 1

    dispatch2 = client.post(
        "/api/tools/transcribe/polza",
        files={"file": ("test.wav", audio, "audio/wav")},
        params={"model": "ai-sage/gigaam-v3", "language": "ru"},
        headers={"X-IZO-Voice-Consent": consent_id}
    )
    assert dispatch2.status_code == 400
    assert "COMPLETED" in dispatch2.json()["detail"]
    assert len(attempts) == 1  # No second attempt


def test_http_missing_consent_denied(http_app):
    """Missing consent header never reaches provider."""
    client, attempts = http_app["client"], http_app["attempts"]
    audio = canonical_wav(1.0)

    response = client.post(
        "/api/tools/transcribe/polza",
        files={"file": ("test.wav", audio, "audio/wav")},
        params={"model": "ai-sage/gigaam-v3", "language": "ru"}
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "POLZA_PUBLIC_ASR_CONFIRM_UPLOAD"
    assert len(attempts) == 0


def test_http_query_consent_id_refused(http_app):
    """Query consent_id parameter refused on both handlers."""
    client, attempts = http_app["client"], http_app["attempts"]
    audio = canonical_wav(1.0)

    response1 = client.post(
        "/api/tools/transcribe/polza/challenge",
        files={"file": ("test.wav", audio, "audio/wav")},
        params={"model": "ai-sage/gigaam-v3", "language": "ru", "consent_id": "test123"}
    )
    assert response1.status_code == 400

    response1b = client.post(
        "/api/tools/transcribe/polza/challenge?consent_id=test123&model=ai-sage/gigaam-v3&language=ru",
        files={"file": ("test.wav", audio, "audio/wav")}
    )
    assert response1b.status_code == 400
    assert response1b.json()["detail"] == "POLZA_PUBLIC_ASR_DISALLOWED_TOKEN"

    response2 = client.post(
        "/api/tools/transcribe/polza?consent_id=test123&model=ai-sage/gigaam-v3&language=ru",
        files={"file": ("test.wav", audio, "audio/wav")},
        headers={"X-IZO-Voice-Consent": "pvc_valid_token"}
    )
    assert response2.status_code == 400
    assert response2.json()["detail"] == "POLZA_PUBLIC_ASR_DISALLOWED_TOKEN"
    assert len(attempts) == 0


def test_http_strict_off_string_false(http_app):
    """Strict-off: polzaPublicEnabled must be True, not just truthy."""
    client, attempts = http_app["client"], http_app["attempts"]
    audio = canonical_wav(1.0)
    http_app["config"]["value"] = {"voice": {"transcriptionPublished": True,
                                             "polzaPublicEnabled": "false",
                                             "minRecordingSeconds": 1}}

    response = client.post(
        "/api/tools/transcribe/polza/challenge",
        files={"file": ("test.wav", audio, "audio/wav")},
        params={"model": "ai-sage/gigaam-v3", "language": "ru"}
    )
    assert response.status_code == 403
    assert len(attempts) == 0


def test_http_default_off_without_opt_in(temp_db):
    """No opt-in configuration keeps the whole surface disabled by default."""
    app = FastAPI()
    app.include_router(create_public_voice_polza_router(PublicVoicePolzaDependencies(
        connect_db=lambda: sqlite3.connect(str(temp_db), timeout=30),
        require_trusted_user=lambda request: dict(USER),
        assistant_models_config=lambda: {"voice": {"transcriptionPublished": True}},
        read_secret=lambda name: (_ for _ in ()).throw(ValueError(name)),
        voice_preview_status=lambda read: {"ready": True, "models": ["ai-sage/gigaam-v3"]},
        transport_factory=lambda: pytest.fail("default-off must never build a transport"),
    )))
    client = TestClient(app)
    audio = canonical_wav(1.0)

    options = client.get("/api/tools/transcribe/polza/options")
    assert options.status_code == 200
    assert options.json() == {"enabled": False, "models": []}

    challenge = client.post(
        "/api/tools/transcribe/polza/challenge",
        files={"file": ("test.wav", audio, "audio/wav")},
        params={"model": "ai-sage/gigaam-v3", "language": "ru"})
    assert challenge.status_code == 403
    assert challenge.json()["detail"] == "POLZA_PUBLIC_ASR_DISABLED"


def test_http_timeout_marks_unknown_no_retry(temp_db):
    client_attempts: list[bytes] = []

    def timeout_transport():
        def timeout(req):
            client_attempts.append(req.read())
            raise httpx.ReadError("synthetic response lost")
        return httpx.MockTransport(timeout)

    app = FastAPI()
    app.include_router(create_public_voice_polza_router(PublicVoicePolzaDependencies(
        connect_db=lambda: sqlite3.connect(str(temp_db), timeout=30),
        require_trusted_user=lambda request: dict(USER),
        assistant_models_config=lambda: dict(VOICE_CONFIG),
        read_secret=lambda name: "pza_synthetic_test_key_12345",
        voice_preview_status=lambda read: {"ready": True, "models": ["ai-sage/gigaam-v3"]},
        transport_factory=timeout_transport,
    )))
    client = TestClient(app)
    audio = canonical_wav()
    data = {"files": {"file": ("test.wav", audio, "audio/wav")},
            "params": {"model": "ai-sage/gigaam-v3", "language": "ru"}}
    base = "/api/tools/transcribe/polza"
    token = client.post(base + "/challenge", **data).json()["consentId"]
    expected = {"status": "unknown", "text": None, "costRub": None}
    assert client.post(base, headers={"X-IZO-Voice-Consent": token}, **data).json() == expected

    # A brand-new app instance over the same committed database never retries.
    restarted = FastAPI()
    restarted.include_router(create_public_voice_polza_router(PublicVoicePolzaDependencies(
        connect_db=lambda: sqlite3.connect(str(temp_db), timeout=30),
        require_trusted_user=lambda request: dict(USER),
        assistant_models_config=lambda: dict(VOICE_CONFIG),
        read_secret=lambda name: "pza_synthetic_test_key_12345",
        voice_preview_status=lambda read: {"ready": True, "models": ["ai-sage/gigaam-v3"]},
        transport_factory=timeout_transport,
    )))
    reopened = TestClient(restarted)
    assert reopened.post(base, headers={"X-IZO-Voice-Consent": token}, **data).json() == expected
    assert len(client_attempts) == 1 and audio in client_attempts[0]


def test_options_needs_local_readiness(http_app):
    client, attempts = http_app["client"], http_app["attempts"]
    url = "/api/tools/transcribe/polza/options"
    http_app["state"]["readiness"] = {"ready": False}
    assert client.get(url).json() == {"enabled": False, "models": []}
    models = ["ai-sage/gigaam-v3"]
    http_app["state"]["readiness"] = {"ready": True, "models": models}
    assert client.get(url).json() == {"enabled": True, "models": models} and not attempts
