"""Admin-only catalog history and selections. They never grant paid admission."""
from datetime import datetime, timezone
import json

from fastapi import HTTPException

from . import polza_catalog as cache
from .polza_studio import PLANS, digest, setting

ARCHIVE = "polza_catalog_archive_v1"
CHOICES = "polza_catalog_targets_v1"


def _store(conn, key, value):
    conn.execute("INSERT INTO admin_settings(key,value_json,updated_at) VALUES(?,?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,updated_at=excluded.updated_at",
                 (key, json.dumps(value, ensure_ascii=False), datetime.now(timezone.utc).isoformat()))


def remember_removed(conn, old, rows):
    current = {row.get("upstreamId") for row in rows}
    previous = {row["upstreamId"]: row for row in old["rows"] if row.get("upstreamId")}
    archive = setting(conn, ARCHIVE, {})
    updated = {key: value for key, value in archive.items() if key not in current}
    for model in previous.keys() - current:
        updated[model] = {**previous[model], "archivedAt": old["fetchedAt"], "archived": True}
    if updated != archive:
        _store(conn, ARCHIVE, updated)


def state(conn):
    catalog = cache.catalog_state(conn)
    archived = setting(conn, ARCHIVE, {})
    choices = setting(conn, CHOICES, {})
    selections = {}
    for row in [*catalog["rows"], *archived.values()]:
        name = row.get("upstreamId")
        if not name or row.get("id") != "polza:" + name:
            continue
        saved = choices.get(name, {})
        stamp = digest(row)
        selections[name] = dict(enabled=saved.get("enabled", False), plans=saved.get("plans", []),
                                revision=digest([saved, stamp]), changed=bool(saved and saved.get("stamp") != stamp))
    return {"selections": selections, "archive": list(archived.values()), "catalogRevision": catalog["revision"]}


def select(conn, payload):
    if not isinstance(payload, dict) or set(payload) != {"model", "revision", "enabled", "plans"}:
        raise HTTPException(422, "POLZA_SELECTION_INVALID")
    model, plans, enabled = payload["model"], payload["plans"], payload["enabled"]
    if (type(enabled) is not bool or not isinstance(model, str) or not isinstance(plans, list)
            or any(tier not in PLANS for tier in plans) or len(set(plans)) != len(plans)
            or (enabled and not plans)):
        raise HTTPException(422, "POLZA_SELECTION_INVALID")
    snapshot = state(conn)
    previous = snapshot["selections"].get(model)
    if not previous or payload["revision"] != previous["revision"]:
        raise HTTPException(409, "POLZA_SELECTION_STALE")
    row = next(item for item in [*cache.catalog_state(conn)["rows"], *snapshot["archive"]]
               if item.get("upstreamId") == model)
    choices = setting(conn, CHOICES, {})
    choices[model] = {"plans": plans, "enabled": enabled, "stamp": digest(row)}
    _store(conn, CHOICES, choices)
    return state(conn)["selections"][model]
