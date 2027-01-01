from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
TOOLS = ROOT / "tools"
for path in (BACKEND, TOOLS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app.storage.backup import BackupError, create_backup, verify_snapshot  # noqa: E402
from backup_transport import (  # noqa: E402
    read_role,
    receive_snapshot,
    stage_snapshot,
    verify_cloud_snapshot,
)


def source(tmp_path: Path) -> tuple[Path, Path, Path]:
    database = tmp_path / "source" / "live.sqlite3"
    media = tmp_path / "source" / "media"
    media.mkdir(parents=True)
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)")
        connection.execute("INSERT INTO users (name) VALUES ('backup-user')")
    (media / "one.webp").write_bytes(b"image-one")
    (media / "nested").mkdir()
    (media / "nested" / "two.png").write_bytes(b"image-two")
    backup_root = tmp_path / "local-backup"
    return database, media, backup_root


def test_stage_and_receive_are_verified_and_immutable(tmp_path: Path) -> None:
    database, media, backup_root = source(tmp_path)
    created = create_backup(database, media, backup_root, require_separate_volume=False)
    cloud_root = tmp_path / "yandex-transport"

    staged = stage_snapshot(backup_root, cloud_root)
    assert staged.snapshot_id == created.snapshot_id
    assert verify_cloud_snapshot(cloud_root, created.snapshot_id) == staged

    # Re-staging a completed snapshot verifies it without rewriting content.
    database_copy = cloud_root / "database" / "snapshots" / created.snapshot_id / "database.sqlite3"
    original_mtime = database_copy.stat().st_mtime_ns
    assert stage_snapshot(backup_root, cloud_root) == staged
    assert database_copy.stat().st_mtime_ns == original_mtime

    replica = tmp_path / "replica-cache"
    received = receive_snapshot(cloud_root, replica, created.snapshot_id)
    assert received == staged
    assert verify_snapshot(replica, created.snapshot_id) == received


def test_cloud_completed_is_published_last_and_tamper_is_detected(tmp_path: Path) -> None:
    database, media, backup_root = source(tmp_path)
    created = create_backup(database, media, backup_root, require_separate_volume=False)
    cloud_root = tmp_path / "cloud"
    stage_snapshot(backup_root, cloud_root)
    manifest = cloud_root / "recovery" / "manifests" / f"{created.snapshot_id}.json"
    manifest.write_text(manifest.read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(BackupError, match="cloud_manifest_checksum_mismatch"):
        verify_cloud_snapshot(cloud_root, created.snapshot_id)


def test_roles_are_fail_closed(tmp_path: Path) -> None:
    primary = tmp_path / "primary.json"
    primary.write_text(json.dumps({"role": "PRIMARY", "databaseWriter": True}), encoding="utf-8")
    standby = tmp_path / "standby.json"
    standby.write_text(json.dumps({"role": "STANDBY", "databaseWriter": False}), encoding="utf-8")
    assert read_role(primary, "PRIMARY")["databaseWriter"] is True
    assert read_role(standby, "STANDBY")["databaseWriter"] is False
    with pytest.raises(BackupError, match="server_role_must_be_standby"):
        read_role(primary, "STANDBY")
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps({"role": "PRIMARY", "databaseWriter": False}), encoding="utf-8")
    with pytest.raises(BackupError, match="primary_database_writer_must_be_true"):
        read_role(broken, "PRIMARY")


def test_local_manifest_index_is_created_before_completion(tmp_path: Path) -> None:
    database, media, backup_root = source(tmp_path)
    created = create_backup(database, media, backup_root, require_separate_volume=False)
    indexed = backup_root / "manifests" / f"{created.snapshot_id}.json"
    assert indexed.read_bytes() == (created.snapshot_dir / "manifest.json").read_bytes()


def _completed_studio(database, clip):
    ident = "pzs_" + "a" * 40
    filename = ident + "-0.mp4"
    studio = database.parent / "polza-studio"
    studio.mkdir()
    if clip:
        (studio / filename).write_bytes(b"synthetic-studio-clip")
    (studio / "must-not-be-exported.key").write_bytes(b"not-a-real-key")
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE jobs(id TEXT, status TEXT, provider TEXT, settings_json TEXT)")
        connection.execute("INSERT INTO jobs VALUES(?,?,?,?)",
                           (ident, "completed", "polza", json.dumps({"files": [filename]})))
    return filename


def test_studio_v2_round_trip_and_old_restore(tmp_path):
    from app.storage.backup import restore_snapshot
    database, media, backup_root = source(tmp_path)
    old = create_backup(database, media, backup_root, require_separate_volume=False)
    old_restored = tmp_path / "restored-old"
    restore_snapshot(backup_root, old_restored, old.snapshot_id)
    assert not (old_restored / "polza-studio").exists()
    filename = _completed_studio(database, True)
    new = create_backup(database, media, backup_root, require_separate_volume=False)
    assert new.media_files == 3 and new.copied_objects == 1
    cloud = tmp_path / "transport"
    assert stage_snapshot(backup_root, cloud, new.snapshot_id).media_files == 3
    replica = tmp_path / "receiver"
    assert receive_snapshot(cloud, replica, new.snapshot_id).media_files == 3
    restored = tmp_path / "restored-v2"
    restore_snapshot(replica, restored, new.snapshot_id)
    assert (restored / "media" / "one.webp").read_bytes() == b"image-one"
    assert (restored / "polza-studio" / filename).read_bytes() == b"synthetic-studio-clip"
    assert list((restored / "polza-studio").iterdir()) == [restored / "polza-studio" / filename]


def test_studio_v2_missing_artifact_never_completes(tmp_path):
    from app.storage.backup import completed_snapshots
    database, media, backup_root = source(tmp_path)
    _completed_studio(database, False)
    with pytest.raises(BackupError, match="studio_history_artifact_missing"):
        create_backup(database, media, backup_root, require_separate_volume=False)
    assert completed_snapshots(backup_root) == []

@pytest.mark.parametrize("damage", ["foreign", "duplicate", "unsafe", "empty", "link"])
def test_studio_source_never_silently_omits_or_substitutes_files(tmp_path, monkeypatch, damage):
    from app.storage.backup import completed_snapshots
    database, media, root = source(tmp_path)
    name = _completed_studio(database, True)
    path = database.parent / "polza-studio" / name
    if damage == "link":
        original = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda p: p == path or original(p))
    elif damage == "empty":
        path.write_bytes(b"")
    else:
        files = {"unsafe": ["../outside.mp4"], "duplicate": [name, name],
                 "foreign": ["pzs_" + "b" * 40 + "-0.mp4"]}[damage]
        with sqlite3.connect(database) as db:
            db.execute("UPDATE jobs SET settings_json=?", (json.dumps({"files": files}),))
    with pytest.raises(BackupError, match="studio_history_"):
        create_backup(database, media, root, require_separate_volume=False)
    assert not completed_snapshots(root)


@pytest.mark.parametrize("transport", [False, True])
@pytest.mark.parametrize("change", ["missing", "extra", "alias"])
def test_studio_rejects_reindexed_mismatch_before_restore(tmp_path, change, transport):
    from app.storage.backup import sha256_file
    database, media, root = source(tmp_path)
    _completed_studio(database, True)
    saved = create_backup(database, media, root, require_separate_volume=False)
    snapshot = saved.snapshot_id
    manifest, marker = saved.snapshot_dir / "manifest.json", saved.snapshot_dir / "COMPLETED"
    if transport:
        cloud = tmp_path / "transport"
        stage_snapshot(root, cloud, snapshot)
        manifest = cloud / "recovery" / "manifests" / f"{snapshot}.json"
        marker = cloud / "database" / "snapshots" / snapshot / "COMPLETED"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    group = data["media"]
    entries = group["files"]
    if change == "missing":
        entries.pop()
    elif change == "extra":
        entries.append(dict(entries[-1], path="polza-studio/pzs_" + "b" * 40 + "-0.mp4"))
    else:
        entries[-1]["path"] = entries[-1]["path"].replace("/", "/./")
    group.update(total_files=len(entries), total_bytes=sum(e["size"] for e in entries))
    manifest.write_text(json.dumps(data), encoding="utf-8")
    marker.write_text(sha256_file(manifest), encoding="ascii")
    with pytest.raises(BackupError, match="studio_history_artifact_mismatch|unsafe_manifest_media_path"):
        if transport:
            receive_snapshot(cloud, tmp_path / "receiver", snapshot)
        else:
            verify_snapshot(root, snapshot)
    assert not (tmp_path / "receiver").exists()


@pytest.mark.parametrize("repeat", range(2))
def test_publication_during_backup_uses_only_snapshotted_jobs(tmp_path, monkeypatch, repeat):
    from app.storage import backup
    database, media, root = source(tmp_path)
    first = _completed_studio(database, True)
    second_id = "pzs_" + "b" * 40
    second = second_id + "-0.mp3"
    folder = database.parent / "polza-studio"
    (folder / second).write_bytes(b"uncommitted")
    with sqlite3.connect(database) as db:
        db.execute("INSERT INTO jobs VALUES(?,?,?,?)", (
            second_id, "processing", "polza", json.dumps({"files": [second]})))
    original = backup._backup_database

    def snapshot_then_publish(source_db, destination):
        metadata = original(source_db, destination)
        with sqlite3.connect(database) as db:
            db.execute("UPDATE jobs SET status='completed' WHERE id=?", (second_id,))
        return metadata

    monkeypatch.setattr(backup, "_backup_database", snapshot_then_publish)
    before = create_backup(database, media, root, require_separate_volume=False)
    after = create_backup(database, media, root, require_separate_volume=False)
    for saved, expected in ((before, {first}), (after, {first, second})):
        destination = tmp_path / saved.snapshot_id
        backup.restore_snapshot(root, destination, saved.snapshot_id)
        assert {file.name for file in (destination / "polza-studio").iterdir()} == expected

@pytest.mark.parametrize("when", ["after-listing", "after-copy"])
def test_studio_truncation_cannot_publish_empty_result(tmp_path, monkeypatch, when):
    from app.storage import backup
    database, media, root = source(tmp_path)
    name = _completed_studio(database, True)
    source_file = database.parent / "polza-studio" / name
    listing = backup._relative_media_files
    copy = backup._copy_stable_media_object

    def scan(folder):
        if when == "after-listing":
            source_file.write_bytes(b"")
        return listing(folder)

    def transfer(path, *args):
        result = copy(path, *args)
        if when == "after-copy" and path == source_file:
            source_file.write_bytes(b"")
        return result

    monkeypatch.setattr(backup, "_relative_media_files", scan)
    monkeypatch.setattr(backup, "_copy_stable_media_object", transfer)
    with pytest.raises(BackupError, match="studio_history_artifact_missing"):
        create_backup(database, media, root, require_separate_volume=False)
    assert backup.completed_snapshots(root) == []
