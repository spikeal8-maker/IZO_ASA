"""Trusted-admin private ComfyUI source registry: status, read-only test, idle-gated activate.

The router owns no business logic: registry loading, canonical input
resolution, the read-only probe and the atomic activation all live in
`app.services.comfyui_source_settings`. Admin input never becomes a raw
dispatch target; only deployment-enrolled sources can be selected.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...services import comfyui_source_settings as source_settings


@dataclass(frozen=True)
class ComfyUISourceDependencies:
    db: Callable[[], AbstractContextManager[Any]]
    require_admin: Callable[[Request], Any]
    audit: Callable[..., None]
    get_base_url: Callable[[], str]
    apply_base_url: Callable[[str], None]
    # Test seam only: production wiring leaves this None so probes use real HTTP.
    probe_transport: Any = None


class ComfyUISourceTestRequest(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    address: str = Field(min_length=1, max_length=255)


class ComfyUISourceActivateRequest(ComfyUISourceTestRequest):
    revision: int = Field(ge=0)


def _result(payload: dict[str, Any]) -> JSONResponse:
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


def create_comfyui_source_router(deps: ComfyUISourceDependencies) -> APIRouter:
    router = APIRouter()

    def _entries_or_503():
        entries, registry_error = source_settings.load_registry()
        if registry_error is not None:
            raise HTTPException(503, registry_error)
        return entries

    @router.get("/api/admin/comfyui-source/status")
    async def comfyui_source_status(request: Request) -> JSONResponse:
        deps.require_admin(request)
        return _result(source_settings.compute_status(db=deps.db, runtime_base_url=deps.get_base_url()))

    @router.post("/api/admin/comfyui-source/test")
    async def comfyui_source_test(req: ComfyUISourceTestRequest, request: Request) -> JSONResponse:
        deps.require_admin(request)
        entries = _entries_or_503()
        try:
            entry = source_settings.resolve_source(entries, req.label, req.address)
        except source_settings.ComfyUISourceError as exc:
            raise HTTPException(exc.status, exc.detail) from exc
        return _result(await source_settings.probe_source(entry, transport=deps.probe_transport))

    @router.post("/api/admin/comfyui-source/activate")
    async def comfyui_source_activate(req: ComfyUISourceActivateRequest, request: Request) -> JSONResponse:
        admin = deps.require_admin(request)
        entries = _entries_or_503()
        try:
            # The dispatch rebind happens INSIDE the activation transaction (see
            # source_settings.activate), so the router must not rebind again.
            payload = source_settings.activate(
                deps.db,
                entries=entries,
                label=req.label,
                address=req.address,
                revision=req.revision,
                actor_internal_user_id=str(admin.get("internal_user_id") or "") or None,
                audit=deps.audit,
                apply_base_url=deps.apply_base_url,
                current_base_url=deps.get_base_url,
                request=request,
            )
        except source_settings.ComfyUISourceError as exc:
            raise HTTPException(exc.status, exc.detail) from exc
        status = source_settings.compute_status(db=deps.db, runtime_base_url=deps.get_base_url())
        return _result({"ok": True, "source": payload, "status": status})

    return router
