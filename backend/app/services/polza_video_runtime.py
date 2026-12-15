"""Lifecycle composition for the optional, separately isolated Polza worker."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import os
from pathlib import Path
import sqlite3
import stat
from time import monotonic

from ..integrations.polza_video_uds import PrivateVideoMedia, ENV, SOCKET
from ..integrations.polza_video_wire import MediaContractError
from ..security.secret_store import SecretStoreError
from .application_lifespan import GenerationConsumerOwner
from .polza_video_scheduler import run_worker
from .polza_video_settlement import tick
from .polza_video_sale import local_sale
from .polza_media_access import audiences


POLZA_VIDEO_CONSUMER = GenerationConsumerOwner()
ENABLE = "IZO_POLZA_VIDEO_WORKER_ENABLED"
SECRET = "polza_api_key"
SALES = "IZO_POLZA_VIDEO_SALES_ENABLED"
_ready_until = 0.0


def _socket_ready() -> bool:
    try:
        return stat.S_ISSOCK(os.stat(SOCKET,follow_symlinks=False).st_mode)
    except OSError:
        return False


def resolve_sale(conn,owner):
    """Last verified short-lived local readiness plus explicit independent release gates."""
    if os.getenv(SALES) != "1" or not configured() or monotonic() >= _ready_until:
        return None
    if not _socket_ready():
        return None
    for plan in audiences(conn, owner):
        sale = local_sale(conn, plan, runtime_allow=True)
        if sale is not None:
            return sale
    return None



def configured() -> bool:
    return os.getenv(ENABLE) == "1" and os.getenv(ENV) == SOCKET


def eviction(evict_existing):
    def for_owner(conn, owner, now):
        user=conn.execute("SELECT * FROM users WHERE id=?",(owner,)).fetchone()
        return evict_existing(conn,user,owner,now=now)
    return for_owner


async def run(connect, secret_get: Callable[[str],str | None], directory: Path, evict, *, allow_job):
    global _ready_until
    _ready_until=0.0

    async def media_client():
        try:
            secret = await asyncio.to_thread(secret_get,SECRET)
            return PrivateVideoMedia(secret or "")
        except (MediaContractError, SecretStoreError):
            return None

    async def advance(owner, job):
        media=await media_client()
        if media is None:
            return "awaiting_readiness"
        return await tick(connect, owner, job, media=media, directory=directory, evict=evict)

    async def readiness():
        global _ready_until
        while True:
            if os.getenv(SALES) == "1":
                media=await media_client()
                _ready_until=monotonic()+7.0 if media is not None and await media.ready() else 0.0
            else:
                _ready_until=0.0
            await asyncio.sleep(2)

    try:
        async with asyncio.TaskGroup() as task_group:
            task_group.create_task(readiness(),name="izo-polza-video-readiness")
            task_group.create_task(run_worker(connect,advance,allow_job=allow_job),name="izo-polza-video-worker")
    finally:
        _ready_until=0.0


def admin_runtime_state() -> str:
    """Admin-only local runtime enum; ready means connection ready, never user availability."""
    if not configured():
        return "worker_disabled"
    if os.getenv(SALES) != "1":
        return "sales_disabled"
    if monotonic() >= _ready_until or not _socket_ready():
        return "relay_not_ready"
    return "ready"
