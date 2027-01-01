"""Private, per-lifespan observations. Never initiate, retry or cancel work here."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import Context, ContextVar, copy_context
from time import monotonic
from typing import Any

# One pulse per start, shared with the owned TaskGroup but not sibling consumers.
_current: ContextVar[Pulse | None] = ContextVar("worker_pulse", default=None)
_starting: ContextVar[dict[str, Any] | None] = ContextVar("starting_workers", default=None)
_NAMES = ("generation-consumer", "polza-image-consumer", "polza-video-consumer", "polza-catalog-autorefresh")


class Pulse:
    """Observe progress, not the existence of a process or task."""

    def __init__(self) -> None:
        self.phase = "starting"
        self.deadline: float | None = monotonic() + 45
        self.success: float | None = None
        self.error: float | None = None
        self.degraded = False
        self.queue: asyncio.Queue | None = None

    def context(self, owner: Any, name: str | None) -> Context:
        registry = _starting.get()
        if registry is not None and owner is not registry["generation-consumer"]:
            # main.startup binds the other unnamed GenerationConsumerOwner to
            # polza_image_queue. Video and catalogue explicitly name themselves.
            registry[name or "polza-image-consumer"] = owner
        context = copy_context()
        context.run(_starting.set, None)
        context.run(_current.set, self)
        return context

    def draining(self) -> None:
        self.phase = "draining"
        self.deadline = None

    def finished(self, task: asyncio.Task) -> None:
        if self.phase in {"failed", "stopped"}:
            return
        expected = self.phase == "draining" and (task.cancelled() or task.exception() is None)
        self.phase = "stopped" if expected else "failed"
        self.queue = None
        self.deadline = None
        if not expected:
            self.error = monotonic()

    def observe(self, phase: str, timeout: int | None, ok: bool | None) -> None:
        if self.phase in {"draining", "failed", "stopped"}:
            return
        now = monotonic()
        self.phase = phase
        self.deadline = None if timeout is None else now + timeout
        if ok is not None:
            self.degraded = not ok
            if ok:
                self.success = now
            else:
                self.error = now

    def snapshot(self) -> dict:
        now = monotonic()
        phase = self.phase
        if self.deadline is not None and now >= self.deadline:
            phase = "stalled"
        if phase in {"draining", "stopped", "failed", "stalled"}:
            readiness = "unavailable"
        elif self.degraded:
            readiness = "degraded"
        elif self.success is None or (phase in {"idle", "polling"} and now - self.success >= 900):
            # Waiting for the first job, or no recent evidence. Neither
            # fabricate success on an empty queue nor time out idle workers.
            readiness = "unknown"
        else:
            readiness = "healthy"
        return {
            "phase": phase,
            "queueDepth": self.queue.qsize() if self.queue is not None else None,
            "readiness": readiness,
            "lastSuccessAgeSeconds": None if self.success is None else int(now - self.success),
            "lastErrorAgeSeconds": None if self.error is None else int(now - self.error),
        }


def delivery(state: str | None, *, stored: bool = True) -> bool | None:
    """An outstanding poll can also mean a lost response. Only completion proves success."""
    if state == "completed":
        return True
    if stored and state == "awaiting_provider":
        return None
    return False


def observe(phase: str, *, timeout: int | None = None, ok: bool | None = None, queue: Any = None) -> None:
    pulse = _current.get()
    if pulse is not None:
        if isinstance(queue, asyncio.Queue):
            pulse.queue = queue
        pulse.observe(phase, timeout, ok)


@contextmanager
def collect_startup(app: Any, generation_owner: Any) -> Iterator[None]:
    """Bind the owner set to this app only. No global last-app registry."""
    registry = {"generation-consumer": generation_owner}
    token = _starting.set(registry)
    try:
        yield
        state = getattr(app, "state", None)
        if state is not None:
            state.runtime_worker_owners = dict(registry)
    finally:
        _starting.reset(token)


def worker_report(app: Any) -> dict:
    """Admin-only local evidence, independent of external probes and sales gates."""
    owners = getattr(app.state, "runtime_worker_owners", {})
    workers = {
        name: owners[name].health() if name in owners else {"phase": "not_started", "readiness": "unavailable"}
        for name in _NAMES
    }
    video = workers["polza-video-consumer"]
    if video["phase"] not in {"not_started", "stopped", "failed"}:
        # Read the existing expiring readiness sample. No new provider probe.
        from .polza_video_runtime import admin_runtime_state
        video["localRelay"] = admin_runtime_state()
        if video["localRelay"] == "relay_not_ready" and video["readiness"] != "unavailable":
            video["readiness"] = "degraded"
    return {"workers": workers}
