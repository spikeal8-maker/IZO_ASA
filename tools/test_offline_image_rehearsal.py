"""Refusal paths for disposable image rehearsals. No Docker or application import."""
import json
from pathlib import Path

import pytest

from tools import offline_image_rehearsal as rehearsal


@pytest.fixture
def roots(tmp_path, monkeypatch):
    base, media = tmp_path / "data", tmp_path / "media"
    for volume in (base, media):
        volume.mkdir()
        (volume / "test-only").write_text("isolated")
    for key in list(rehearsal.os.environ):
        if key.startswith(("POLZA_", "OPENROUTER_", "TELEGRAM_", "MAX_", "SMTP_", "YOOKASSA_", "PAYMENT_",
                           "SESSION_", "ADMIN_", "UNISENDER_", "QWEN_")):
            monkeypatch.delenv(key)
    for k, v in {
        "APP_ENV": "test", "ENV": "test", "MODE": "test", "BOT_MODE": "disabled",
        "DATABASE_URL": str(base / "app.sqlite3"), "MEDIA_DIR": str(media), "IZO_SECRET_DIR": "/home/izo/secrets",
        "IZO_POLZA_CATALOG_AUTO_REFRESH": "0", "TELEGRAM_POLLING_ENABLED": "false", "MAX_POLLING_ENABLED": "false",
    }.items():
        monkeypatch.setenv(k, v)
    return base, media


def test_rehearsal_requires_fresh_marked_volumes(roots):
    rehearsal.validate("init", *roots, ["lo"])
    (roots[0] / "app.sqlite3").write_bytes(b"existing")
    with pytest.raises(RuntimeError, match="new volume"):
        rehearsal.validate("init", *roots, ["lo"])
    assert (roots[0] / "app.sqlite3").read_bytes() == b"existing"
    (roots[0] / "test-only").unlink()
    with pytest.raises(RuntimeError, match="unmarked"):
        rehearsal.validate("recreate", *roots, ["lo"])


@pytest.mark.parametrize("key", [
    "MODE", "DATABASE_URL", "POLZA_API_KEY", "BOT_MODE", "MAX_POLLING_ENABLED", "UNISENDER_API_KEY",
    "SESSION_HMAC_SECRET", "ADMIN_ONE_TIME_CODE", "TELEGRAM_WEBHOOK_SECRET", "MAX_WEBHOOK_SECRET",
])
def test_unsafe_environment_is_rejected(roots, monkeypatch, key):
    monkeypatch.setenv(key, "unexpected")
    with pytest.raises(RuntimeError):
        rehearsal.validate("init", *roots, ["lo"])


def test_network_and_incomplete_rehearsal_are_rejected(roots):
    with pytest.raises(RuntimeError, match="network"):
        rehearsal.validate("init", *roots, ["lo", "eth0"])
    with pytest.raises(RuntimeError, match="incomplete"):
        rehearsal.validate("recreate", *roots, ["lo"])
    for name in ("app.sqlite3", "synthetic", "expected", "charges"):
        (roots[0] / name).touch()
    (roots[0] / "phase").write_text("init")
    rehearsal.validate("recreate", *roots, ["lo"])
    with pytest.raises(RuntimeError, match="out of order"):
        rehearsal.validate("rollback", *roots, ["lo"])


@pytest.mark.parametrize("field", ["expected", "charges"])
def test_snapshot_mismatch_cannot_replace_the_original(tmp_path: Path, field, monkeypatch):
    monkeypatch.setattr(rehearsal, "DATA", tmp_path)
    rehearsal.snapshot(field, [1, 2], True)
    rehearsal.snapshot(field, [1, 2], False)
    with pytest.raises(RuntimeError, match="replay mismatch"):
        rehearsal.snapshot(field, [1, 3], False)
    assert json.loads((tmp_path / field).read_text()) == [1, 2]


def test_dotenv_is_rejected_before_application_import(tmp_path):
    entry = tmp_path / "main.py"
    rehearsal.reject_dotenv(entry)
    (tmp_path / ".env").touch()
    with pytest.raises(RuntimeError, match="unexpected dotenv"):
        rehearsal.reject_dotenv(entry)
