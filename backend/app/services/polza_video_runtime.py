"""Lifecycle composition for the optional, separately isolated Polza worker."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import stat
from time import monotonic

from ..integrations.polza_video_uds import PrivateVideoMedia, ENV, SOCKET
from ..integrations.polza_video_wire import MediaContractError
from ..security.secret_store import SecretStoreError
from . import polza_video_qa as qa
from .application_lifespan import GenerationConsumerOwner
from .polza_video_scheduler import run_worker
from .polza_video_settlement import tick
from .polza_video_sale import local_sale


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
    qa_active, scope = qa.current()
    if not configured() or monotonic() >= _ready_until:
        return None
    if not (qa.can_offer(conn,scope,owner) if qa_active else os.getenv(SALES) == "1"):
        return None
    if not _socket_ready():
        return None
    row=conn.execute("SELECT plan FROM users WHERE id=?",(owner,)).fetchone()
    sale=local_sale(conn,str(row[0] or "").lower(),runtime_allow=True) if row else None
    if sale is not None and qa_active and not qa.can_offer(conn,scope,owner,sale):
        return None
    return sale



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

    def permitted(conn,job):
        active, scope = qa.current()
        return allow_job(conn,job) and (not active or qa.can_work(conn,scope,job))

    async def advance(owner, job):
        with closing(connect()) as conn:
            if not permitted(conn,job):
                return "awaiting_readiness"
        media=await media_client()
        if media is None:
            return "awaiting_readiness"
        return await tick(connect, owner, job, media=media, directory=directory, evict=evict)

    async def readiness():
        global _ready_until
        while True:
            active, scope = qa.current()
            readiness_requested = (scope is not None) if active else (os.getenv(SALES) == "1")
            if readiness_requested:
                media=await media_client()
                _ready_until=monotonic()+7.0 if media is not None and await media.ready() else 0.0
            else:
                _ready_until=0.0
            await asyncio.sleep(2)

    try:
        async with asyncio.TaskGroup() as task_group:
            task_group.create_task(readiness(),name="izo-polza-video-readiness")
            task_group.create_task(run_worker(connect,advance,allow_job=permitted),name="izo-polza-video-worker")
    finally:
        _ready_until=0.0


def admin_runtime_state() -> str:
    """Admin-only local runtime enum; ready means connection ready, never user availability."""
    if not configured():
        return "worker_disabled"
    if qa.current()[0] or os.getenv(SALES) != "1":
        return "sales_disabled"
    if monotonic() >= _ready_until or not _socket_ready():
        return "relay_not_ready"
    return "ready"
