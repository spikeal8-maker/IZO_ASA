"""In-process generation queue consumer and one-shot task startup."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from . import runtime_health
from .history_replay import HistoricalReplayBlocked, HistoryReplayConfigurationError


class GenerationQueue(Protocol):
    async def get(self) -> str: ...

    def task_done(self) -> None: ...


@dataclass(frozen=True)
class GenerationQueueRuntime:
    queue: GenerationQueue
    jobs: Mapping[str, dict[str, Any]]
    parse_request: Callable[[dict[str, Any]], Any]
    perf_counter: Callable[[], float]
    build_worker_runtime: Callable[[], Any]
    process_job: Callable[..., Awaitable[None]]
    history_guard: Callable[[str], None] | None = None
    history_guard_required: bool = False


async def consume_generation_queue(runtime: GenerationQueueRuntime) -> None:
    while True:
        runtime_health.observe("idle", queue=runtime.queue)
        job_id = await runtime.queue.get()
        runtime_health.observe("processing", timeout=900)
        try:
            if runtime.history_guard is not None:
                runtime.history_guard(job_id)
            elif runtime.history_guard_required:
                raise HistoryReplayConfigurationError("Generation queue history guard is required")
            job = runtime.jobs[job_id]
            request, started_at = runtime.parse_request(job["request"]), runtime.perf_counter()
            worker_runtime = runtime.build_worker_runtime()
            await runtime.process_job(job_id, job, request, worker_runtime, started_at=started_at)
            status = job.get("status")
            if status != "cancelled":
                state = status if status in {"completed", "failed"} else job.get("polzaStatus")
                runtime_health.observe("idle", ok=runtime_health.delivery(state))
        except HistoricalReplayBlocked:
            continue
        finally:
            runtime.queue.task_done()


def start_generation_consumer_once(
    *,
    already_started: bool,
    create_task: Callable[[Awaitable[None]], Any],
    consumer: Callable[[], Awaitable[None]],
) -> bool:
    if already_started:
        return True
    create_task(consumer())
    return True
