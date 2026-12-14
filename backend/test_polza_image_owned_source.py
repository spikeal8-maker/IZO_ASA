import os
import sqlite3

import pytest

from app.services.polza_image_owned_source import MAX_BYTES, load_owned_image_source, supported_platform

OWN = "/api/media/a.png"
physical = pytest.mark.skipif(not supported_platform(), reason="requires anchored no-follow filesystem reads")


def load(root, url=OWN, *, row_owner="owner", deleted=None, image_id="img"):
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE images (id TEXT PRIMARY KEY, user_id TEXT, deleted_at TEXT, url TEXT)")
        conn.execute("INSERT INTO images VALUES ('img', ?, ?, ?)", (row_owner, deleted, url))
        return load_owned_image_source(conn, trusted_root=root, image_id=image_id, user_id="owner")


@pytest.mark.parametrize("kwargs", [
    {"row_owner": "other"}, {"image_id": "wrong"}, {"deleted": "2026-12-01"},
    {"image_id": "/api/media/a.png"}, {"image_id": None}, {"image_id": "x" * 181},
    *[{"url": url} for url in (None, "", "https://example.invalid/a.png", "/api/media/../a.png",
                             "/api/media/sub/a.png", "/api/media/%2e.png", "/api/media/a.png#b",
                             "/media/a.png", "/api/media/a.gif", "/api/media/" + "a" * 130 + ".png")],
])
def test_denies_wrong_owner_id_deleted_or_unsafe_url_before_open(tmp_path, kwargs):
    with pytest.raises(ValueError, match="^POLZA_IMAGE_SOURCE_NOT_FOUND$"):
        load(tmp_path / "missing-dir", **kwargs)


@pytest.mark.skipif(supported_platform(), reason="unsupported platform guard")
def test_fails_closed_without_platform_guards(tmp_path):
    (tmp_path / "a.png").write_bytes(b"synthetic")
    with pytest.raises(ValueError, match="^POLZA_IMAGE_SOURCE_UNAVAILABLE$"):
        load(tmp_path)


@physical
@pytest.mark.parametrize("size", [1, MAX_BYTES])
def test_accepts_exact_owned_file_without_exposing_bytes_or_path(tmp_path, size):
    data = b"x" * size
    (tmp_path / "a.png").write_bytes(data)
    result = load(tmp_path, OWN + "?userId=owner")
    assert (result.image_id, result.user_id, result.data) == ("img", "owner", data)
    assert "data=" not in repr(result) and str(tmp_path) not in repr(result)


@physical
@pytest.mark.parametrize("case", ["missing", "empty", "oversize", "dir", "fifo", "symlink", "root-symlink"])
def test_rejects_missing_oversized_and_nonregular_without_paths(tmp_path, case):
    root = tmp_path / "media"
    root.mkdir()
    target = root / "a.png"
    if case in {"empty", "oversize"}:
        target.write_bytes(b"x" * (MAX_BYTES + 1 if case == "oversize" else 0))
    elif case == "dir":
        target.mkdir()
    elif case == "fifo":
        os.mkfifo(target)
    elif case == "symlink":
        outside = tmp_path / "outside.png"
        outside.write_bytes(b"x")
        target.symlink_to(outside)
    elif case == "root-symlink":
        target.write_bytes(b"x")
        root = tmp_path / "link"
        root.symlink_to(target.parent, target_is_directory=True)
    with pytest.raises(ValueError, match="^POLZA_IMAGE_SOURCE_UNAVAILABLE$") as exc:
        load(root)
    assert str(tmp_path) not in str(exc.value)


@physical
@pytest.mark.parametrize("size", [0, MAX_BYTES + 101])
def test_rejects_source_resized_after_fstat(tmp_path, monkeypatch, size):
    target = tmp_path / "a.png"
    target.write_bytes(b"before")
    real_open = os.fdopen
    def altered(fd, *args, **kwargs):
        target.write_bytes(b"x" * size)
        return real_open(fd, *args, **kwargs)
    monkeypatch.setattr(os, "fdopen", altered)
    with pytest.raises(ValueError, match="^POLZA_IMAGE_SOURCE_UNAVAILABLE$"):
        load(tmp_path)
