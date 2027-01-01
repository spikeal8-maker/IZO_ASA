"""Run as stdin inside disposable offline API containers only.

Use the same two marked volumes for init, recreate, rollback and recheck.
The launcher must allocate fresh volumes, mount no production files, disable
networking, mount empty tmpfs secrets and discard the volumes after the run.
Only the external inference boundary is replaced.
"""
from contextlib import closing
import hashlib
from importlib.util import find_spec
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import time
from types import SimpleNamespace


DATA = Path("/home/izo/data")
MEDIA = Path("/home/izo/media")
THREADS = "/api/phone/chat/threads"
PHASES = ("init", "recreate", "rollback", "recheck")


def check(ok, label):
    if not ok:
        raise RuntimeError(label)


def validate(phase, base, media, interfaces):
    check(phase in PHASES and set(interfaces) == {"lo"}, "unsafe phase or network")
    expected = {
        "APP_ENV": "test", "ENV": "test", "MODE": "test", "BOT_MODE": "disabled",
        "DATABASE_URL": str(base / "app.sqlite3"), "MEDIA_DIR": str(media),
        "IZO_SECRET_DIR": "/home/izo/secrets", "IZO_POLZA_CATALOG_AUTO_REFRESH": "0",
        "TELEGRAM_POLLING_ENABLED": "false", "MAX_POLLING_ENABLED": "false",
    }
    check(all(os.getenv(k) == v for k, v in expected.items()), "unsafe test configuration")
    check(not any(os.environ.get(k) for k in (
        "OPENROUTER_API_KEY", "POLZA_API_KEY", "TELEGRAM_BOT_TOKEN", "MAX_BOT_TOKEN", "SMTP_PASSWORD",
        "SESSION_HMAC_SECRET", "ADMIN_ONE_TIME_CODE", "UNISENDER_API_KEY",
        "TELEGRAM_WEBHOOK_SECRET", "MAX_WEBHOOK_SECRET", "QWEN_API_KEY", "SMTP_LOGIN",
        "YOOKASSA_SECRET_KEY", "PAYMENT_PROVIDER_TOKEN", "MAX_WEBHOOK_URL")), "credentials in test environment")
    for volume in (base, media):
        marker = volume / "test-only"
        check(not volume.is_symlink() and marker.is_file() and not marker.is_symlink()
              and marker.read_text() == "isolated", "unmarked test volume")
        if phase == "init":
            check(set(volume.iterdir()) == {marker}, "expected a new volume")
    if phase != "init":
        for name in ("app.sqlite3", "synthetic", "expected", "charges", "phase"):
            check((base / name).is_file() and not (base / name).is_symlink(), "incomplete previous run")
        check((base / "phase").read_text() == PHASES[PHASES.index(phase) - 1], "out of order")


def sign_in(client, email, password, initial):
    auth = dict(email=email, password=password, platform="web_desktop")
    if initial:
        response = client.post("/api/auth/password/register-v2", json=dict(
            **auth, password_repeat=password, accepted_terms=True, accepted_privacy=True, accepted_personal_data=True))
    else:
        response = client.post("/api/auth/password/login-v2", json=auth)
    check(response.status_code == 200 and client.get("/api/me-v2").status_code == 200, "account")


def verify_thread(client, initial):
    if initial:
        res = client.post(THREADS, json={"title": "Synthetic", "imageModelId": "fixture/one"})
        check(res.status_code == 200 and res.json()["thread"]["imageModelId"] == "fixture/one", "first choice")
        thread = res.json()["thread"]["id"]
        update = client.patch(THREADS + "/" + thread, json={"imageModelId": "fixture/two"})
        check(update.status_code == 200 and update.json()["thread"]["imageModelId"] == "fixture/two", "change")
    rows = client.get(THREADS).json()["threads"]
    check(len(rows) == 1 and rows[0]["imageModelId"] == "fixture/two", "thread lost or duplicated")


def submit(client):
    res = client.post("/api/generate", json={
        "prompt": "a test", "mode": "text_to_image", "width": 704, "height": 704, "steps": 1, "provider": "comfyui",
    }, headers={"Idempotency-Key": "offline-recreate-test-15002"})
    check(res.status_code in (200, 202), "image request rejected")
    job = res.json().get("id") or res.json().get("jobId")
    check(job, "missing job")
    return job


def snapshot(name, value, initial):
    path = DATA / name
    if initial:
        with path.open("x") as handle:
            handle.write(json.dumps(value))
    check(path.read_text() == json.dumps(value), "replay mismatch " + name)


def image_flow(client, calls, initial):
    job = submit(client)
    for _ in range(120):
        state = client.get("/api/jobs/" + job).json()
        if state.get("status") in ("completed", "failed"):
            break
        time.sleep(.1)
    check(state.get("status") == "completed", "job failed or stalled")
    check(submit(client) == job and calls == ([job] if initial else []), "repeat submission")
    uri = state.get("resultUrl")
    check(uri and uri.startswith("/") and not uri.startswith("//"), "unexpected result")
    content = client.get(uri)
    check(content.status_code == 200 and len(content.content) > 100, "download")
    with closing(sqlite3.connect("file:" + str(DATA / "app.sqlite3") + "?mode=ro", uri=True)) as conn:
        [(image_id,)] = conn.execute("SELECT id FROM images").fetchall()
    snapshot("expected", [job, image_id, hashlib.sha256(content.content).hexdigest()], initial)
    own = "/api/gallery/" + image_id
    if initial:
        check(client.post(own + "/favorite", json={"isFavorite": True}).status_code == 200, "favorite")
    favorites = client.get("/api/gallery/page?filter=favorite")
    check(favorites.status_code == 200 and image_id in favorites.text, "favorite lost")
    check(client.post(own + "/use-as", json={"target": "image_to_image"}).status_code == 200, "reuse")
    client.cookies.clear()
    check(client.get(uri).status_code in (401, 403, 404), "non-private image")
    check(client.get(THREADS).status_code in (401, 403), "anonymous access")
    return uri, own, image_id


def reject_dotenv(entry):
    dotenv = Path(entry).resolve().with_name(".env")
    check(not dotenv.exists() and not dotenv.is_symlink(), "unexpected dotenv")


def run(phase):
    start = time.monotonic()
    validate(phase, DATA, MEDIA, os.listdir("/sys/class/net"))
    check(os.getuid() == 10001 and not os.listdir("/home/izo/secrets"), "unsafe runtime")
    spec = find_spec("main")
    check(spec is not None and spec.origin, "missing application")
    reject_dotenv(spec.origin)
    attempts, calls = [], []

    def offline(*args, **kwargs):
        attempts.append(1)
        raise OSError("external connection forbidden")

    socket.socket.connect = socket.socket.connect_ex = socket.getaddrinfo = offline
    import main
    from fastapi.testclient import TestClient

    db = DATA / "app.sqlite3"
    check(main.DB_PATH == db and main.MEDIA == MEDIA and not main.is_production_like_env(), "unsafe app state")

    async def fake(req, job):
        calls.append(job["id"])
        image, thumb = main.mock_image(req, job["id"])
        return SimpleNamespace(image_path=image, thumbnail_path=thumb, history={}, prompt_id="offline")

    main.send_to_comfyui = fake
    initial = phase == "init"
    if initial:
        (DATA / "synthetic").write_text("Test1!" + secrets.token_hex(18))
    password = (DATA / "synthetic").read_text()
    headers = {"Origin": "https://izo.alikinas.ru"}
    with TestClient(main.app, base_url="https://testserver", headers=headers) as client:
        health = client.get("/api/health")
        check(health.status_code == 200 and health.json()["ready"] is True, "readiness")
        check(main.GENERATION_CONSUMER.running, "missing worker")
        cold_ms = round((time.monotonic() - start) * 1000)
        sign_in(client, "isolated@example.com", password, initial)
        verify_thread(client, initial)
        uri, own, image_id = image_flow(client, calls, initial)
        sign_in(client, "other@example.com", password, initial)
        check(client.get(uri).status_code in (403, 404) and client.get(own).status_code in (403, 404), "other account")
        page = client.get("/api/gallery/page")
        check(page.status_code == 200 and image_id not in page.text
              and client.get(THREADS).json()["threads"] == [], "history leak")
    check(not main.GENERATION_CONSUMER.running, "worker not drained")
    check(not attempts and len(calls) == int(initial), "unexpected request")
    with closing(sqlite3.connect("file:" + str(db) + "?mode=ro", uri=True)) as conn:
        check(conn.execute("PRAGMA quick_check").fetchall() == [("ok",)], "integrity")
        check(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1, "unexpected generation")
        charges = conn.execute("SELECT COUNT(*),sum(delta) FROM token_ledger WHERE delta<0").fetchone()
        check(charges[0] <= 1, "unexpected deduction")
        snapshot("charges", charges, initial)
    (DATA / "phase").write_text(phase)
    print("SHADOW_OK", json.dumps(dict(
        phase=phase, startupMs=cold_ms, databaseBytes=db.stat().st_size, threads=1, networkAttempts=0,
        generationJobs=1, fakeCalls=len(calls), workerStopped=True, foreignDenied=True, debits=charges[0], favorite=True,
    )))


if __name__ == "__main__":
    run(os.environ["IZO_SHADOW_STEP"])
