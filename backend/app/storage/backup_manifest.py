"""Shared snapshot layout and private Studio artifact validation."""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path, PurePosixPath


MANIFEST_VERSION = 1
STUDIO_VERSION = 2
_STUDIO_NAME = re.compile(r"(pzs_[a-f0-9]{40})-[01]\.(?:glb|wav|mp3|mp4|png|jpeg|webp)")


class BackupError(RuntimeError):
    """A backup or restore safety invariant was not satisfied."""


def supported(manifest, snapshot_id: str) -> bool:
    return (
        isinstance(manifest, dict) and type(manifest.get("version")) is int
        and manifest["version"] in (MANIFEST_VERSION, STUDIO_VERSION)
        and manifest.get("snapshot_id") == snapshot_id
    )


def destination_for(value: str, version: int) -> tuple[str, Path]:
    """The manifest never selects an arbitrary restore root."""
    if not isinstance(value, str) or "\\" in value or ":" in value or "\x00" in value:
        raise BackupError("unsafe_manifest_media_path")
    pure = PurePosixPath(value)
    if pure.is_absolute() or not pure.parts or any(p in {"", ".", ".."} for p in value.split("/")):
        raise BackupError("unsafe_manifest_media_path")
    if version == MANIFEST_VERSION:
        return "media", Path(*pure.parts)
    prefix, *parts = pure.parts
    if prefix == "gallery" and parts:
        return "media", Path(*parts)
    if prefix == "polza-studio" and len(parts) == 1 and _STUDIO_NAME.fullmatch(parts[0]):
        return "polza-studio", Path(parts[0])
    raise BackupError("manifest_media_namespace_invalid")


def studio_names(database: Path) -> set[str]:
    """Read the frozen DB, never the active jobs queue, when creating the backup."""
    names: set[str] = set()
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone():
            return names
        rows = db.execute(
            "SELECT id,settings_json FROM jobs WHERE status='completed' "
            "AND provider='polza' AND id GLOB 'pzs_*'"
        )
        for ident, raw in rows:
            try:
                record = json.loads(raw)
                files = record["files"]
            except (TypeError, KeyError, ValueError, RecursionError) as exc:
                raise BackupError("studio_history_files_invalid") from exc
            if not isinstance(files, list) or len(files) > 2:
                raise BackupError("studio_history_files_invalid")
            if not files and record.get("kind") in ("video", "image", "3d", "music", "tts"):
                raise BackupError("studio_history_artifact_missing")
            for name in files:
                match = _STUDIO_NAME.fullmatch(name) if isinstance(name, str) else None
                if not match or match[1] != ident or name in names:
                    raise BackupError("studio_history_filename_invalid")
                names.add(name)
    return names


def studio_identity(source: Path) -> tuple[int, int, int, int]:
    if source.is_symlink() or source.resolve() != source or not source.is_file():
        raise BackupError("studio_history_artifact_missing")
    info = source.stat()
    if not info.st_size:
        raise BackupError("studio_history_artifact_missing")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def studio_sources(database: Path, folder: Path) -> list[tuple[str, Path]]:
    names = studio_names(database)
    if folder.is_symlink() or folder.resolve() != folder or (folder.exists() and not folder.is_dir()):
        raise BackupError("studio_root_invalid")
    sources = []
    for name in sorted(names):
        source = folder / name
        studio_identity(source)
        sources.append(("polza-studio/" + name, source))
    return sources


def verify_studio(database: Path, manifest: dict) -> None:
    if manifest["version"] == STUDIO_VERSION:
        present = set()
        for entry in manifest["media"]["files"]:
            if entry["path"].startswith("polza-studio/"):
                if not entry["size"]:
                    raise BackupError("studio_history_artifact_missing")
                present.add(entry["path"].removeprefix("polza-studio/"))
        if present != studio_names(database):
            raise BackupError("studio_history_artifact_mismatch")
