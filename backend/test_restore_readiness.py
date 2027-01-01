"""Restore a disposable IZO schema and gallery into a new root, without starting workers."""
import asyncio
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import httpx
from PIL import Image
import pytest

import main
from app.database import migrations
from app.storage.backup import create_backup, restore_snapshot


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
    for name, size in (("result.png", 8), ("thumb.png", 4)):
        Image.new("RGB", (size, size), "green").save(main.MEDIA / name)
    root = tmp_path / "backup"
    saved = create_backup(main.DB_PATH, main.MEDIA, root, require_separate_volume=False)
    return root, saved


async def readiness():
    # ASGITransport dispatches the real application route in process, without lifespan or sockets.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://testserver") as client:
        response = await client.get("/api/health")
        assert response.status_code == 200
        return response.json()["ready"]


@pytest.mark.parametrize("damage", ["none", "migration"])
def test_restored_application_database(tmp_path, monkeypatch, damage):
    root, saved = make_snapshot(tmp_path)
    destination = tmp_path / "restore"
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
    assert asyncio.run(readiness()) is True
