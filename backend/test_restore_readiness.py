"""Exercise a restored IZO application, including lifespan, without external services."""
import asyncio
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
from time import perf_counter

import httpx
from PIL import Image
import pytest

import main
from app.database import migrations
from app.storage.backup import create_backup, restore_snapshot


STUDIO_ID = "pzs_" + "a" * 40
ARTIFACT = STUDIO_ID + "-0.png"


def make_snapshot(tmp_path: Path):
    # The backend autouse fixture owns both roots. Never target a configured DB.
    assert main.DB_PATH.is_relative_to(tmp_path) and main.MEDIA.is_relative_to(tmp_path)
    assert not main.is_production_like_env()
    main.init_db()
    stamp = datetime.now(timezone.utc).isoformat()
    with closing(main.db()) as db, db:
        db.execute(
            "INSERT INTO users(id,language,role,plan,token_balance,created_at,last_login_at) "
            "VALUES('demo-restore','ru','user','mini',0,?,?)", (stamp, stamp),
        )
        db.execute(
            "INSERT INTO jobs(id,user_id,mode,provider,status,progress,prompt_original,settings_json,created_at) "
            "VALUES('job-restore','demo-restore','text_to_image','fixture','completed',100,'test','{}',?)",
            (stamp,),
        )
        db.execute(
            "INSERT INTO images(id,user_id,job_id,url,thumbnail_url,width,height,mode,provider,"
            "prompt_original,prompt_translated,settings_json,is_favorite,created_at) "
            "VALUES('pic-restore','demo-restore','job-restore','/media/result.png','/media/thumb.png',"
            "8,8,'text_to_image','fixture','test','','{}',0,?)", (stamp,),
        )
        record = {"files": [ARTIFACT], "model": "fixture", "kind": "image", "settled": True, "tokens": 3}
        db.execute(
            "INSERT INTO jobs(id,user_id,mode,provider,status,progress,prompt_original,settings_json,created_at) "
            "VALUES(?,'demo-restore','studio_image','polza','completed',100,'test',?,?)",
            (STUDIO_ID, json.dumps(record), stamp),
        )
        db.execute(
            "INSERT INTO token_ledger(id,user_id,delta,reason,meta_json,created_at) "
            "VALUES('demo-charge','demo-restore',-3,'generation',?,?)",
            (json.dumps({"jobId": STUDIO_ID}), stamp),
        )
        db.execute(
            "INSERT INTO users(id,language,role,plan,token_balance,created_at,last_login_at) "
            "VALUES('demo-other','ru','user','free',0,?,?)", (stamp, stamp),
        )
    committed = datetime.now(timezone.utc)
    studio = main.DB_PATH.parent / "polza-studio"
    studio.mkdir()
    Image.new("RGB", (4, 4), "blue").save(studio / ARTIFACT)
    for name, size in (("result.png", 8), ("thumb.png", 4)):
        Image.new("RGB", (size, size), "green").save(main.MEDIA / name)
    root = tmp_path / "backup"
    saved = create_backup(main.DB_PATH, main.MEDIA, root, require_separate_volume=False)
    return root, saved, committed, (studio / ARTIFACT).read_bytes()


async def readiness():
    # Dispatch in process against the running application.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://testserver") as client:
        response = await client.get("/api/health")
        assert response.status_code == 200
        return response.json()["ready"]


@pytest.mark.parametrize("damage", ["none", "migration"])
def test_restored_application_database(tmp_path, monkeypatch, damage):
    root, saved, committed, expected = make_snapshot(tmp_path)
    destination = tmp_path / "restore"
    recovery_point_age = (datetime.now(timezone.utc) - committed).total_seconds()
    start = perf_counter()
    result = restore_snapshot(root, destination)
    assert result.snapshot_id == saved.snapshot_id
    monkeypatch.setattr(main, "DB_PATH", destination / "database.sqlite3")
    monkeypatch.setattr(main, "MEDIA", destination / "media")
    monkeypatch.setattr(main, "AVATAR_DIR", main.MEDIA / "avatars")
    monkeypatch.setattr(main, "DB_GUARD_STATUS", {})
    if damage == "migration":
        with closing(main.db()) as db, db:
            db.execute("UPDATE schema_migrations SET checksum='damaged' WHERE version=1")
        with pytest.raises(RuntimeError, match="MIGRATION_DEFINITION_MISMATCH"):
            main.init_db()
        return

    definitions = sorted(
        (m.version, m.name, m.checksum)
        for m in vars(migrations).values() if isinstance(m, migrations.MigrationDefinition)
    )
    with closing(main.db()) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        ledger = db.execute("SELECT version,name,checksum FROM schema_migrations ORDER BY version")
        assert [tuple(row) for row in ledger] == definitions
        assert db.execute("PRAGMA user_version").fetchone()[0] == definitions[-1][0]
        urls = db.execute("SELECT url,thumbnail_url FROM images WHERE id='pic-restore'").fetchone()
        assert urls is not None
        restored = {main.local_media_path_from_url(url) for url in urls}
        assert restored == {main.MEDIA / "result.png", main.MEDIA / "thumb.png"}
        assert restored == {p for p in main.MEDIA.rglob("*") if p.is_file()}
        for path in restored:
            with Image.open(path) as image:
                image.verify()
    main.db_guard_preflight()
    main.init_db()
    main.enforce_db_guard_after_migrations()
    with closing(main.db()) as db, db:
        main.history_replay.seal_restored_history(db, snapshot_id=saved.snapshot_id)
    monkeypatch.setenv("IZO_PREPROD_PRESERVE_HISTORY", "1")
    monkeypatch.setenv("IZO_HISTORY_SNAPSHOT_ID", saved.snapshot_id)
    monkeypatch.setenv("IZO_POLZA_CATALOG_AUTO_REFRESH", "0")
    monkeypatch.setenv("IZO_POLZA_IMAGE_ADMISSION_ENABLED", "0")
    monkeypatch.delenv("POLZA_CATALOG_UNIX_SOCKET", raising=False)
    monkeypatch.setattr(main, "FEED_VIDEO_PUBLICATION_ENABLED", False)
    monkeypatch.setattr(main, "images", {})
    monkeypatch.setattr(main, "jobs", {})
    monkeypatch.setattr(main, "queue", None)
    monkeypatch.setattr(main, "polza_image_queue", None)
    recovered_at = asyncio.run(probe_restored_app(monkeypatch, expected))
    with closing(main.db()) as db:
        assert [row[0] for row in db.execute(
            "SELECT delta FROM token_ledger WHERE user_id='demo-restore' AND reason='generation'"
        )] == [-3]
    assert not main.GENERATION_CONSUMER.running
    assert main.feed_video_publication_worker_task is None
    print("RESTORE_REHEARSAL", json.dumps({
        "scope": "synthetic", "snapshot": result.snapshot_id, "ready": True,
        "rpoSeconds": recovery_point_age, "rtoSeconds": recovered_at - start,
        "lastCommitUtc": committed.isoformat(), "mediaFiles": result.media_files,
        "studioFiles": 1, "foreignAccess": 404, "chargesReplayed": 0,
    }, sort_keys=True))


async def probe_restored_app(monkeypatch, expected):
    attempts = []

    def offline(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("restore must not access the network")

    actor = {"legacy_user_id": "demo-restore", "internal_user_id": "demo-restore"}
    with monkeypatch.context() as guard:
        guard.setattr(socket.socket, "connect", offline)
        guard.setattr(socket.socket, "connect_ex", offline)
        guard.setattr(socket, "getaddrinfo", offline)
        guard.setattr(main, "resolve_trusted_user", lambda request: actor.copy())
        guard.setattr(main, "expire_paid_plan_if_needed", lambda owner: None)
        async with main.app.router.lifespan_context(main.app):
            assert await readiness() is True
            assert "pic-restore" in main.images and STUDIO_ID in main.jobs
            assert main.GENERATION_CONSUMER.running
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                base = "/api/polza/studio"
                history = await client.get(base + "/history?workspace=image",
                                           headers={"X-IZO-Studio-Owner": "demo-restore"})
                assert history.status_code == 200
                job, = history.json()["items"]
                assert job["id"] == STUDIO_ID and job["files"] == [ARTIFACT] and job["settled"]
                path = base + "/file/" + ARTIFACT
                response = await client.get(path)
                assert response.status_code == 200 and response.content == expected
                assert "private" in response.headers["Cache-Control"]
                actor.update(legacy_user_id="demo-other", internal_user_id="demo-other")
                assert (await client.get(path)).status_code == 404
                recovered_at = perf_counter()
    assert not attempts
    return recovered_at
