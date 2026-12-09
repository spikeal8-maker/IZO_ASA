"""Trusted-admin Polza credentials and draft pricing; no paid routing."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from contextlib import closing
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from ...integrations.polza_balance import check_polza_key
from ...security.secret_store import SecretStoreError

KEY_NAME = "polza_api_key"
SETTINGS_KEY = "polza_text_pricing_draft_v1"
KEY = re.compile(r"pza_[A-Za-z0-9_-]{8,508}")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
PRICE = re.compile(r"(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,8})?")
PRICE_FIELDS = ("costIn", "costOut", "priceIn", "priceOut")


def result(payload: dict[str, Any]) -> JSONResponse:
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


async def read_json(request: Request, limit: int) -> dict:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "POLZA_JSON_REQUIRED")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "POLZA_REQUEST_TOO_LARGE")
        body.extend(chunk)
    try:
        value = json.loads(body)
        if isinstance(value, dict):
            return value
    except (ValueError, RecursionError):
        pass
    raise HTTPException(422, "POLZA_INVALID_REQUEST")


def validate_pricing(payload: dict) -> tuple[int, list[dict]]:
    revision, rows = payload.get("revision"), payload.get("rows")
    if (set(payload) != {"revision", "rows"} or type(revision) is not int
            or not 0 <= revision < 2**53 - 1 or not isinstance(rows, list) or len(rows) > 120):
        raise HTTPException(422, "POLZA_INVALID_PRICING")
    ids: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"modelId", *PRICE_FIELDS}:
            raise HTTPException(422, "POLZA_INVALID_PRICE_ROW")
        model = row["modelId"]
        if not isinstance(model, str) or not MODEL.fullmatch(model) or model.lower() in ids:
            raise HTTPException(422, "POLZA_INVALID_MODEL_ID")
        ids.add(model.lower())
        for field in PRICE_FIELDS:
            value = row[field]
            if value is not None and (not isinstance(value, str) or not PRICE.fullmatch(value)):
                raise HTTPException(422, "POLZA_INVALID_PRICE_ROW")
    return revision, rows


def _pricing(conn: Any) -> dict:
    row = conn.execute("SELECT value_json FROM admin_settings WHERE key = ?", (SETTINGS_KEY,)).fetchone()
    if row is None:
        return {"revision": 0, "rows": []}
    try:
        value = json.loads(row[0])
        if isinstance(value, dict):
            validate_pricing(value)
            return value
    except (ValueError, HTTPException):
        pass
    raise HTTPException(503, "POLZA_SETTINGS_UNAVAILABLE")


def create_polza_admin_router(
    deps: Any, probe: Callable[[str], Awaitable[dict]] = check_polza_key,
) -> APIRouter:
    router = APIRouter(prefix="/polza")

    def get_key() -> str:
        try:
            return deps.secret_get(KEY_NAME) or ""
        except SecretStoreError:
            raise HTTPException(503, "POLZA_SECRET_STORE_UNAVAILABLE") from None

    def audit(conn: Any, actor: dict, action: str, request: Request, after: dict) -> None:
        deps.record_audit(
            conn, "admin_polza_" + action, actor_internal_user_id=actor.get("internal_user_id"),
            entity_type="provider_config", entity_id="polza", after=after, request=request,
        )

    @router.get("/settings")
    async def settings(request: Request) -> JSONResponse:
        deps.require_admin(request)
        configured = bool(await asyncio.to_thread(get_key))
        with closing(deps.db()) as conn, conn:
            return result({"configured": configured, "pricing": _pricing(conn)})

    @router.put("/key")
    async def save(request: Request) -> JSONResponse:
        actor = deps.require_admin(request)
        payload = await read_json(request, 2048)
        value = payload.get("key")
        key = value.strip() if isinstance(value, str) else ""
        if set(payload) != {"key"} or not KEY.fullmatch(key):
            raise HTTPException(422, "POLZA_KEY_FORMAT_INVALID")
        try:
            await asyncio.to_thread(deps.secret_set, KEY_NAME, key)
        except SecretStoreError:
            raise HTTPException(503, "POLZA_KEY_SAVE_UNCONFIRMED") from None
        with closing(deps.db()) as conn, conn:
            audit(conn, actor, "key_saved", request, {"configured": True})
        return result({"configured": True})

    @router.delete("/key")
    async def remove(request: Request) -> JSONResponse:
        actor = deps.require_admin(request)
        try:
            await asyncio.to_thread(deps.secret_delete, KEY_NAME)
        except SecretStoreError:
            raise HTTPException(503, "POLZA_KEY_DELETE_UNCONFIRMED") from None
        with closing(deps.db()) as conn, conn:
            audit(conn, actor, "key_removed", request, {"configured": False})
        return result({"configured": False})

    @router.post("/key/check")
    async def check(request: Request) -> JSONResponse:
        deps.require_admin(request)
        key = await asyncio.to_thread(get_key)
        if not key:
            return result({"configured": False, "verified": False, "reason": "NO_KEY"})
        return result({"configured": True, **await probe(key)})

    @router.put("/pricing")
    async def save_pricing(request: Request) -> JSONResponse:
        actor = deps.require_admin(request)
        rev, rows = validate_pricing(await read_json(request, 65_536))
        value = {"revision": rev + 1, "rows": rows}
        with closing(deps.db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if _pricing(conn)["revision"] != rev:
                raise HTTPException(409, "POLZA_PRICING_STALE")
            conn.execute(
                "INSERT INTO admin_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                (SETTINGS_KEY, json.dumps(value, separators=(",", ":")), datetime.now(timezone.utc).isoformat()),
            )
            audit(conn, actor, "pricing_saved", request, {"revision": rev + 1, "modelCount": len(rows)})
        return result({"pricing": value})

    return router
