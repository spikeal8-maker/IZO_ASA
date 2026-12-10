"""Comfy Config UI admin actions relocated from the composition shell.

COMFY-SOURCE-REGISTRY-001 extracts the three mutating Config UI handlers
(reload/switch/interrupt) verbatim into this bounded router so the new
ComfyUI source registry can be composed without growing the protected shell.
Behavior is unchanged and stays covered by backend/test_admin_v2.py.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Awaitable, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field


class AdminConfigUiActionV2Request(BaseModel):
    reason: str = ""


class AdminConfigUiSwitchRequest(BaseModel):
    profileId: Literal["flux_klein_9b", "flux_klein_4b"]
    reason: str = Field(default="глобальное переключение Config UI", min_length=3, max_length=300)


@dataclass(frozen=True)
class ComfyUiConfigDependencies:
    require_admin: Callable[[Request], Any]
    truncate_admin_text: Callable[..., str]
    interrupt_comfyui_prompt: Callable[[], Awaitable[Any]]
    free_comfyui_models: Callable[[], Awaitable[Any]]
    invalidate_models_page_cache: Callable[[], None]
    compute_config_ui_status: Callable[[], Awaitable[dict[str, Any]]]
    db: Callable[[], AbstractContextManager[Any]]
    audit: Callable[..., None]
    get_model_settings: Callable[[], dict[str, Any]]
    save_setting: Callable[[str, dict[str, Any]], None]
    saved_setting: Callable[[str], dict[str, Any] | None]
    snapshot_active_job_ids: Callable[[], list[Any]]


def create_comfyui_config_router(deps: ComfyUiConfigDependencies) -> APIRouter:
    router = APIRouter()

    @router.post("/api/admin/config-ui/reload-v2")
    async def admin_config_ui_reload_v2(req: AdminConfigUiActionV2Request, request: Request) -> dict[str, Any]:
        admin = deps.require_admin(request)
        reason = deps.truncate_admin_text(req.reason, 300).strip()
        if not reason:
            raise HTTPException(400, "Укажите причину.")
        await deps.interrupt_comfyui_prompt()
        freed = await deps.free_comfyui_models()
        deps.invalidate_models_page_cache()
        status = await deps.compute_config_ui_status()
        with deps.db() as conn:
            deps.audit(
                conn,
                "admin_config_ui_reload",
                actor_internal_user_id=admin["internal_user_id"],
                entity_type="system",
                entity_id="config-ui",
                after={"reason": reason, "status": status.get("status"), "memory_freed": freed},
                request=request,
            )
        return {"ok": True, "reloaded": True, "memoryFreed": freed, "status": status}

    @router.post("/api/admin/config-ui/switch-v2")
    async def admin_config_ui_switch_v2(req: AdminConfigUiSwitchRequest, request: Request) -> dict[str, Any]:
        admin = deps.require_admin(request)
        before = deps.get_model_settings().get("editModelProfile") or "flux_klein_9b"
        await deps.interrupt_comfyui_prompt()
        freed = await deps.free_comfyui_models()
        deps.save_setting("models", {"editModelProfile": req.profileId, "poseModelProfile": req.profileId})
        current_routes = (deps.saved_setting("generation_routes") or {}).get("routes") or []
        if current_routes:
            deps.save_setting("generation_routes", {"routes": [{**route, "modelProfileId": req.profileId} if route.get("provider") == "local" else route for route in current_routes]})
        deps.invalidate_models_page_cache()
        status = await deps.compute_config_ui_status()
        with deps.db() as conn:
            deps.audit(conn, "admin_config_ui_switch", actor_internal_user_id=admin["internal_user_id"], entity_type="system", entity_id="config-ui", before={"profileId": before}, after={"profileId": req.profileId, "reason": req.reason, "memory_freed": freed}, request=request)
        return {"ok": True, "profileId": req.profileId, "memoryFreed": freed, "status": status}

    @router.post("/api/admin/config-ui/interrupt-v2")
    async def admin_config_ui_interrupt_v2(req: AdminConfigUiActionV2Request, request: Request) -> dict[str, Any]:
        admin = deps.require_admin(request)
        reason = deps.truncate_admin_text(req.reason, 300).strip()
        if not reason:
            raise HTTPException(400, "Укажите причину.")
        active_before = deps.snapshot_active_job_ids()
        await deps.interrupt_comfyui_prompt()
        status = await deps.compute_config_ui_status()
        with deps.db() as conn:
            deps.audit(
                conn,
                "admin_config_ui_interrupt",
                actor_internal_user_id=admin["internal_user_id"],
                entity_type="system",
                entity_id="comfyui",
                after={"reason": reason, "active_jobs_before": active_before, "status": status.get("status")},
                request=request,
            )
        return {"ok": True, "interrupted": True, "active_jobs_before": active_before, "status": status}

    return router