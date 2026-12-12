from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .client import ComfyLtxClient
from .profiles import LtxProfile, estimate_local_ltx_billing, resolve_local_ltx_profile
from .public_readiness import local_public_readiness, local_readiness_reason
from .workflow import build_ltx_prompt
from ..history_replay import history_policy_for_connection


class LocalLtxRequestError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def normalize_runtime_settings(
    requested: dict[str, Any], current: dict[str, Any], *, has_active_job: bool
) -> dict[str, Any]:
    profile = str(requested.get("videoProfile") or "local/ltx-2.3-fast-q3")
    if profile not in {"local/ltx-2.3-fast-q3", "local/ltx-2.3-standard-q4"}:
        raise LocalLtxRequestError(422, "Неизвестный профиль локальной видеомодели.")
    current_profile = str(current.get("videoProfile") or "local/ltx-2.3-fast-q3")
    if has_active_job and profile != current_profile:
        raise LocalLtxRequestError(
            409, "Нельзя переключать Q3/Q4 во время активной видеогенерации."
        )
    return {
        "imageEnabled": requested.get("imageEnabled") is not False,
        "videoEnabled": requested.get("videoEnabled") is not False,
        "videoProfile": profile,
    }


def recover_missing_job_state(
    state: dict[str, Any], created_at_value: Any, *, grace_seconds: int = 60
) -> dict[str, Any] | None:
    if str(state.get("status") or "") != "missing":
        return state
    try:
        created_at = datetime.fromisoformat(str(created_at_value).replace("Z", "+00:00"))
        age_seconds = (datetime.now(timezone.utc) - created_at).total_seconds()
    except (TypeError, ValueError):
        age_seconds = grace_seconds
    if age_seconds < grace_seconds:
        return None
    return {
        "status": "failed",
        "error": (
            "Локальная видеогенерация была потеряна после перезапуска "
            "видеосервиса. Токены возвращены; задачу можно запустить снова."
        ),
    }


async def admin_runtime_status(
    *, client: ComfyLtxClient, server_enabled: bool, settings_enabled: bool,
    profile_model_id: str, open_db: Callable[[], Any], workflow_path: Path,
) -> dict[str, Any]:
    readiness = await client.readiness(strict=True)
    gpu_ready = bool(readiness.get("ready"))
    gpu = readiness.get("device")
    vram = readiness.get("vramTotal")
    profile = resolve_local_ltx_profile(profile_model_id) or resolve_local_ltx_profile("local/ltx-2.3-fast-q3")
    workflow_status: dict[str, Any] = {"ok": False, "code": "gpu_unavailable"}
    if gpu_ready and profile:
        workflow_status = await client.check_workflow_requirements(profile=profile, workflow_path=workflow_path)
    enabled = server_enabled and settings_enabled
    all_ready = enabled and gpu_ready and workflow_status["ok"]
    try:
        # Keep only the origin; neither credentials nor URL path/params belong in the UI.
        url = urlsplit(client.base_url)
        host = url.hostname
        port = url.port
        origin = (
            f"{url.scheme}://{f'[{host}]' if ':' in host else host}{f':{port}' if port else ''}"
            if url.scheme in {"http", "https"} and host else None
        )
    except ValueError:
        origin = None
    with open_db() as conn:
        jobs = [
            dict(row)
            for row in conn.execute(
                "SELECT id,status,progress,created_at FROM jobs "
                "WHERE provider='local_ltx' AND status IN "
                "('submitting','queued','pending','in_progress','finalizing') "
                "ORDER BY created_at"
            ).fetchall()
        ]

    return {
        "video": {
            "ready": gpu_ready,
            "enabled": enabled,
            "server_enabled": server_enabled,
            "settings_enabled": settings_enabled,
            "base_url": origin,
            "gpu": gpu[:160] if isinstance(gpu, str) else None,
            "vramTotal": vram if type(vram) is int and vram > 0 else None,
            "profile": profile.model_id if profile else None,
            "active_jobs": jobs,
            "workflow": workflow_status,
            "all_ready": all_ready,
            "profiles": [
                {"id": "local/ltx-2.3-fast-q3", "label": "Q3 — быстрее"},
                {"id": "local/ltx-2.3-standard-q4", "label": "Q4 — качественнее"},
            ],
            "aspect_ratios": ["16:9", "9:16", "1:1"],
            "resolution": "480p",
        }
    }


async def validate_and_submit_local_ltx_job(
    req: Any,
    *,
    user_id: str,
    profile: LtxProfile,
    workflow_path: Path,
    client: ComfyLtxClient,
    **callbacks: Any,
) -> dict[str, Any]:
    if req.mode != "text_to_video":
        raise LocalLtxRequestError(422, "Локальный LTX пока поддерживает только генерацию по тексту.")
    if req.generateAudio:
        raise LocalLtxRequestError(422, "Локальный LTX пока работает без генерации звука.")
    if req.duration not in profile.durations:
        raise LocalLtxRequestError(422, "Локальный LTX поддерживает ролики длительностью 2 или 4 секунды.")
    if req.resolution != "480p" or req.aspectRatio not in {"16:9", "9:16", "1:1"}:
        raise LocalLtxRequestError(
            422, "Локальный LTX поддерживает 480p в форматах 16:9, 9:16 и 1:1."
        )
    if not workflow_path.is_file():
        raise LocalLtxRequestError(503, "Серверный workflow LTX 2.3 не установлен.")
    with callbacks["open_db"]() as conn:
        allowed, bindings = history_policy_for_connection(conn).where_allowed("jobs", "id")
        active = conn.execute(
            f"""
            SELECT id,created_at,settings_json
            FROM jobs
            WHERE provider='local_ltx'
              AND status IN ('submitting','queued','pending','in_progress','finalizing') AND ({allowed})
            LIMIT 1
            """,
            bindings,
        ).fetchone()
    if active is not None:
        settings = json.loads(active["settings_json"] or "{}")
        prompt_id = str(settings.get("comfyPromptId") or "")
        if prompt_id:
            try:
                recovered = recover_missing_job_state(
                    await client.status(prompt_id), active["created_at"]
                )
            except Exception:
                recovered = None
            if recovered and recovered.get("status") == "failed":
                with callbacks["open_db"]() as conn:
                    history_policy_for_connection(conn).require_allowed("jobs", active["id"])
                    callbacks["refund_tokens"](
                        conn, active["id"], reason="video_lost_after_restart"
                    )
                    conn.execute(
                        "UPDATE jobs SET status='failed',progress=100,error_message=?,"
                        "completed_at=? WHERE id=?",
                        (
                            recovered.get("error"),
                            datetime.now(timezone.utc).isoformat(),
                            active["id"],
                        ),
                    )
                active = None
    if active is not None:
        raise LocalLtxRequestError(
            409,
            "Локальный LTX уже выполняет другое видео. Дождитесь завершения текущего задания.",
        )
    ready, reason = await local_public_readiness(
        client=client, workflow_path=workflow_path, profile=profile, flags_enabled=True, fresh=True,
    )
    if not ready:
        raise LocalLtxRequestError(503, local_readiness_reason(reason))
    return await submit_local_ltx_job(
        req,
        user_id=user_id,
        profile=profile,
        workflow_path=workflow_path,
        client=client,
        **callbacks,
    )


async def submit_local_ltx_job(
    req: Any,
    *,
    user_id: str,
    profile: LtxProfile,
    workflow_path: Path,
    client: ComfyLtxClient,
    open_db: Callable[[], Any],
    reserve_storage: Callable[[Any, Any, str], Any],
    charge_tokens: Callable[..., dict[str, Any]],
    refund_tokens: Callable[..., bool],
) -> dict[str, Any]:
    billing = estimate_local_ltx_billing(profile, duration=req.duration)
    job_id = f"video_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    with open_db() as conn:
        history_policy_for_connection(conn).require_allowed("jobs", job_id)
    prompt = build_ltx_prompt(
        workflow_path,
        profile=profile,
        text=req.prompt,
        duration=req.duration,
        aspect_ratio=req.aspectRatio,
        filename_prefix=f"izo_ltx/{job_id}",
    )
    now = datetime.now(timezone.utc).isoformat()
    try:
        with open_db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            # Recheck after the asynchronous probe, under the write lock and before charging.
            allowed, bindings = history_policy_for_connection(conn).where_allowed("jobs", "id")
            active = conn.execute(
                "SELECT 1 FROM jobs WHERE provider='local_ltx' "
                "AND status IN ('submitting','queued','pending','in_progress','finalizing') "
                f"AND ({allowed}) LIMIT 1", bindings,
            ).fetchone()
            if active is not None:
                raise LocalLtxRequestError(
                    409, "Локальный LTX уже выполняет другое видео. Дождитесь завершения текущего задания."
                )
            locked_user = conn.execute(
                "SELECT * FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
            reserve_storage(conn, locked_user, user_id)
            charge = charge_tokens(
                conn,
                user_id,
                int(billing["chargedTokens"]),
                job_id,
                req,
                billing,
            )
            settings = {
                "model": req.model,
                "localLtxProfile": profile.model_id,
                "duration": req.duration,
                "resolution": req.resolution,
                "aspectRatio": req.aspectRatio,
                "generateAudio": False,
                "tokenCost": billing["chargedTokens"],
                "localLtxBilling": billing,
            }
            conn.execute(
                "INSERT INTO jobs "
                "(id,user_id,mode,provider,status,progress,prompt_original,settings_json,created_at,started_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    job_id,
                    user_id,
                    req.mode,
                    "local_ltx",
                    "submitting",
                    5,
                    req.prompt.strip(),
                    json.dumps(settings, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        prompt_id = await client.submit(prompt, client_id=job_id)
    except LocalLtxRequestError:
        # The transactional slot check has not reserved storage, charged or inserted a job.
        raise
    except Exception:
        with open_db() as conn:
            refund_tokens(conn, job_id, reason="video_submit_failed")
            conn.execute(
                "UPDATE jobs SET status='failed',progress=100,error_message=?,completed_at=? WHERE id=?",
                (
                    "Не удалось запустить локальный LTX.",
                    datetime.now(timezone.utc).isoformat(),
                    job_id,
                ),
            )
        raise
    with open_db() as conn:
        row = conn.execute(
            "SELECT settings_json FROM jobs WHERE id=?",
            (job_id,),
        ).fetchone()
        settings = json.loads(row["settings_json"]) if row else {}
        settings["comfyPromptId"] = prompt_id
        conn.execute(
            "UPDATE jobs SET status='queued',progress=10,settings_json=? WHERE id=?",
            (json.dumps(settings, ensure_ascii=False), job_id),
        )
    return {
        "id": job_id,
        "status": "queued",
        "progress": 10,
        "tokenCost": billing["chargedTokens"],
        "tokenBalance": charge["new_balance"],
    }
