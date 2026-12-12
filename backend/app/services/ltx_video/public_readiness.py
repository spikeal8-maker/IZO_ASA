"""Bounded read-only proof for the public local-video choices."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from .client import ComfyLtxClient
from .profiles import LtxProfile, resolve_local_ltx_profile

# A single wall-time budget covers both fixed metadata reads, including client setup.
# The shorter 2 s budget cancelled a healthy probe under ordinary Windows load.
PUBLIC_READINESS_TIMEOUT_SECONDS = 4.0
POSITIVE_CACHE_SECONDS = 10.0
NEGATIVE_CACHE_SECONDS = 3.0
DEFAULT_PROFILE = "local/ltx-2.3-fast-q3"


def local_readiness_reason(reason: str) -> str:
    if reason == "disabled":
        return "Локальная генерация видео сейчас отключена."
    return "Локальный видеосервис сейчас недоступен. Попробуйте позже."


class LocalReadinessCache:
    def __init__(self) -> None:
        self.entries: dict[tuple, tuple[bool, float]] = {}
        self.flights: dict[tuple, asyncio.Future[bool]] = {}

    async def confirm(
        self, key: tuple, *, client: ComfyLtxClient, path: Path,
        profile: LtxProfile, fresh: bool, timeout_seconds: float,
    ) -> bool:
        prior = self.entries.get(key)
        if not fresh and prior is not None and prior[1] > time.monotonic():
            return prior[0]
        self.entries.pop(key, None)
        # Request-owned coalescing: no detached task and no provider probe
        # at all after the request owner is cancelled.
        loop = asyncio.get_running_loop()
        flight_key = (loop, key)
        existing = self.flights.get(flight_key)
        if existing is not None:
            return await asyncio.shield(existing)
        if len(self.flights) >= 8:
            return False
        flight = loop.create_future()
        self.flights[flight_key] = flight
        ready = False
        try:
            async with asyncio.timeout(timeout_seconds):
                gpu = await client.readiness(strict=True)
                if isinstance(gpu, dict) and gpu.get("ready") is True:
                    workflow = await client.check_workflow_requirements(profile=profile, workflow_path=path)
                    ready = isinstance(workflow, dict) and workflow.get("ok") is True
        except (TimeoutError, OSError, ValueError):
            pass
        finally:
            self.flights.pop(flight_key, None)
            if not flight.done():
                flight.set_result(ready)

        self.entries[key] = (ready, time.monotonic() + (POSITIVE_CACHE_SECONDS if ready else NEGATIVE_CACHE_SECONDS))
        if len(self.entries) > 24:
            self.entries.pop(min(self.entries, key=lambda item: self.entries[item][1]), None)
        return ready


_CACHE = LocalReadinessCache()


async def local_public_readiness(
    *, client: ComfyLtxClient, workflow_path: Path, profile: LtxProfile,
    flags_enabled: bool, fresh: bool = False, cache: LocalReadinessCache | None = None,
    timeout_seconds: float = PUBLIC_READINESS_TIMEOUT_SECONDS,
) -> tuple[bool, str]:
    if not flags_enabled:
        return False, "disabled"
    try:
        info = workflow_path.stat()
    except OSError:
        return False, "unavailable"
    key = (
        client.base_url, str(workflow_path), info.st_ino, info.st_mtime_ns, info.st_size,
        profile.model_id, profile.quantization, profile.steps,
    )
    ready = await (cache or _CACHE).confirm(
        key, client=client, path=workflow_path, profile=profile, fresh=fresh,
        timeout_seconds=timeout_seconds,
    )
    return ready, "" if ready else "unavailable"


async def public_catalog_admission(
    *, client: ComfyLtxClient, workflow_path: Path, server_enabled: bool, settings: dict,
) -> tuple[bool, str]:
    selected = str(settings.get("videoProfile") or DEFAULT_PROFILE)
    if not server_enabled or settings.get("videoEnabled") is False:
        return False, selected
    profile = resolve_local_ltx_profile(selected) or resolve_local_ltx_profile(DEFAULT_PROFILE)
    if profile is None:
        return False, selected
    ready, _ = await local_public_readiness(
        client=client, workflow_path=workflow_path, profile=profile, flags_enabled=True,
    )
    return ready, profile.model_id
