"""Single generation-job orchestration through injected runtime callbacks."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from .history_replay import HistoricalReplayBlocked, HistoryReplayConfigurationError

from . import generation_results
from .polza_image_runtime import Outcome as PolzaImageOutcome


class ComfyUIWorkerResult(Protocol):
    prompt_id: str
    image_path: Any
    thumbnail_path: Any
    history: Any


class OpenRouterWorkerResult(generation_results.OpenRouterGenerationResult, Protocol):
    image_path: Any
    thumbnail_path: Any


@dataclass(frozen=True)
class OpenRouterSettlement:
    billing: dict[str, Any]
    actual_tokens: int
    token_adjustment: dict[str, Any]


@dataclass(frozen=True)
class GenerationWorkerRuntime:
    comfyui_mock_fallback: bool
    persist_job: Callable[[dict[str, Any], Any], None]
    refund_tokens: Callable[[str, str], bool]
    send_to_comfyui: Callable[[Any, dict[str, Any]], Awaitable[ComfyUIWorkerResult | None]]
    send_to_openrouter: Callable[[Any, dict[str, Any]], Awaitable[OpenRouterWorkerResult]]
    settle_openrouter: Callable[[str, dict[str, Any], OpenRouterWorkerResult], OpenRouterSettlement]
    mock_image: Callable[[Any, str], tuple[Any, Any]]
    gallery_quota: Callable[[str], dict[str, Any]]
    evict_gallery: Callable[[str, dict[str, Any], str], int]
    public_url: Callable[[Any, str], str]
    new_image_id: Callable[[], str]
    now_iso: Callable[[], str]
    perf_counter: Callable[[], float]
    sleep: Callable[[float], Awaitable[None]]
    save_image: Callable[[dict[str, Any], str, str, Any, str], Awaitable[None]]
    register_transient_image: Callable[[dict[str, Any]], None]
    history_guard: Callable[[str], None] | None = None
    history_guard_required: bool = False
    advance_polza_image: Callable[[str, str, str], Awaitable[PolzaImageOutcome]] | None = None
    requeue_polza_image: Callable[[str], None] | None = None


async def process_generation_job(
    job_id: str,
    job: dict[str, Any],
    request: generation_results.GenerationRequest,
    runtime: GenerationWorkerRuntime,
    *,
    started_at: float,
) -> None:
    if runtime.history_guard is None and runtime.history_guard_required:
        raise HistoryReplayConfigurationError("Generation worker history guard is required")
    try:
        if runtime.history_guard is not None:
            runtime.history_guard(job_id)
    except HistoricalReplayBlocked:
        return
    polza = request.provider == "polza"
    polza_files = None
    try:
        if polza:
            if job.get("status") == "cancelled":
                return  # Do not dispatch or refund a cancelled paid job.
            if runtime.advance_polza_image is None or runtime.requeue_polza_image is None:
                raise RuntimeError("POLZA_IMAGE_RELAY_OFFLINE")
            outcome = await runtime.advance_polza_image(job_id, job["userId"], request.prompt)
            if outcome.cost_rub is not None:
                job["polzaCostRub"] = format(outcome.cost_rub, "f")
            job["polzaStatus"] = outcome.status
            if outcome.status in {"awaiting_readiness", "awaiting_provider", "awaiting_artifact"}:
                polls = int(job.get("polzaPolls") or 0) + 1
                pending_state = job["status"] if outcome.status == "awaiting_readiness" else "running"
                job.update(status=pending_state, progress=12 if pending_state == "queued" else 45, polzaPolls=polls)
                if polls < 36:
                    runtime.persist_job(job, request)
                    runtime.requeue_polza_image(job_id)
                    return
                raise RuntimeError("POLZA_IMAGE_RECONCILIATION_REQUIRED")
            if outcome.status != "ready" or outcome.files is None:
                raise RuntimeError("POLZA_IMAGE_RECONCILIATION_REQUIRED")
            polza_files = outcome.files
        if job.get("status") == "cancelled" and not polza:
            runtime.refund_tokens(job_id, "cancelled_before_start")
            runtime.persist_job(job, request)
            return

        if not job.get("startedAt"):
            job["startedAt"] = runtime.now_iso()
        job.update(status="uploading", progress=12, message="Загружаем изображения")
        runtime.persist_job(job, request)
        if not polza:
            await runtime.sleep(0.5)

        prompt_id = None
        image_path = None
        thumbnail_path = None
        comfyui_history = None
        openrouter_result: OpenRouterWorkerResult | None = None
        if polza_files is not None:
            image_path, thumbnail_path = polza_files.image_path, polza_files.thumbnail_path
        elif request.provider == "comfyui":
            job.update(status="sent_to_comfyui", progress=24, message="Отправляем в ComfyUI")
            runtime.persist_job(job, request)
            result = await runtime.send_to_comfyui(request, job)
            if result:
                prompt_id = result.prompt_id
                image_path = result.image_path
                thumbnail_path = result.thumbnail_path
                comfyui_history = result.history
        elif request.provider == "openrouter":
            openrouter_result = await runtime.send_to_openrouter(request, job)
            image_path = openrouter_result.image_path
            thumbnail_path = openrouter_result.thumbnail_path
            settlement = runtime.settle_openrouter(job_id, job, openrouter_result)
            job.update(
                openrouterModel=openrouter_result.model,
                openrouterResponseId=openrouter_result.response_id,
                openrouterUsage=openrouter_result.usage,
                openrouterCostUsd=openrouter_result.cost_usd,
                openrouterBilling=settlement.billing,
                tokenCost=int(settlement.token_adjustment.get("settled") or settlement.actual_tokens),
                tokenAdjustment=settlement.token_adjustment,
            )

        if not image_path:
            if request.provider == "comfyui" and not runtime.comfyui_mock_fallback:
                raise RuntimeError("ComfyUI не вернул изображение, mock fallback отключён.")
            if request.provider == "openrouter":
                raise RuntimeError("OpenRouter не вернул изображение.")
            await runtime.sleep(0.8)
            for progress in (38, 52, 67, 81, 94):
                if job["status"] == "cancelled":
                    break
                job.update(status="running", progress=progress, message="Генерация изображения")
                runtime.persist_job(job, request)
                await runtime.sleep(0.45)

        if job["status"] == "cancelled" and not polza:
            runtime.refund_tokens(job_id, "cancelled_during_generation")
            runtime.persist_job(job, request)
            return

        if not image_path or not thumbnail_path:
            if polza:
                raise RuntimeError("POLZA_IMAGE_RECONCILIATION_REQUIRED")
            image_path, thumbnail_path = runtime.mock_image(request, job_id)

        user_id = job.get("userId", "demo_user")
        gallery_quota = runtime.gallery_quota(user_id)
        image_id = runtime.new_image_id()
        created_at = runtime.now_iso()
        record = generation_results.build_generation_image_record(
            image_id=image_id,
            user_id=user_id,
            image_url=runtime.public_url(image_path, user_id),
            thumbnail_url=runtime.public_url(thumbnail_path, user_id),
            request=request,
            job=job,
            created_at=created_at,
            generation_time_ms=int((runtime.perf_counter() - started_at) * 1000),
            comfyui_prompt_id=prompt_id,
            comfyui_history=comfyui_history,
            openrouter_result=openrouter_result,
        )

        if polza_files is not None:
            record.update(width=polza_files.width, height=polza_files.height)
        if gallery_quota["gallery_full"]:
            evicted_count = runtime.evict_gallery(user_id, gallery_quota, created_at)
            if evicted_count:
                await runtime.save_image(record, job_id, user_id, request, created_at)
                save_status = "saved"
                result_image_id = image_id
            else:
                runtime.register_transient_image(record)
                save_status = "quota_full"
                result_image_id = None
            gallery_quota = runtime.gallery_quota(user_id)
        else:
            await runtime.save_image(record, job_id, user_id, request, created_at)
            gallery_quota = runtime.gallery_quota(user_id)
            save_status = "saved"
            result_image_id = image_id

        generation_results.complete_generation_job(
            job,
            record=record,
            result_image_id=result_image_id,
            gallery_save_status=save_status,
            gallery_quota=gallery_quota,
            completed_at=created_at,
        )
        runtime.persist_job(job, request)
    except Exception as exc:
        if polza:
            exc = RuntimeError("POLZA_IMAGE_RECONCILIATION_REQUIRED")
        else:
            runtime.refund_tokens(job_id, "generation_failed")
        generation_results.fail_generation_job(
            job,
            error=exc,
            completed_at=runtime.now_iso(),
        )
        runtime.persist_job(job, request)
