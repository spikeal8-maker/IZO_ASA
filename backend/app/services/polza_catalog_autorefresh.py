"""Bounded best-effort refresh of the shared anonymous Polza catalog."""

from __future__ import annotations

import asyncio
from contextlib import closing, suppress
from functools import partial
import logging
import os
from pathlib import PurePosixPath
from datetime import datetime, timedelta, timezone
import sqlite3

from . import polza_catalog as cache, runtime_health
from .application_lifespan import GenerationConsumerOwner
from .polza_catalog_supplier_rates import OBSERVATION_VERSION

MAX_AGE = timedelta(hours=4)
NORMAL_CHECK_SECONDS = 300
RETRY_SECONDS = 900
ENABLE = "IZO_POLZA_CATALOG_AUTO_REFRESH"
PRESERVED_CACHE_ONLY = "IZO_POLZA_CATALOG_AUTO_REFRESH_PRESERVED_CACHE_ONLY"
PRESERVED_SOCKET = "/run/izo-polza-catalog/catalog.sock"
OWNER = GenerationConsumerOwner("polza-catalog-autorefresh")
_LOG = logging.getLogger(__name__)


def start_if_configured(connect, *, preserve_history: bool) -> bool:
    """One owner after explicit runtime opt-in, no key or alternate transport."""
    path = (os.getenv(cache.CATALOG_SOCK_ENV) or "").strip()
    if os.getenv(ENABLE) != "1" or not PurePosixPath(path).is_absolute():
        return False
    if preserve_history and (os.getenv(PRESERVED_CACHE_ONLY) != "1" or path != PRESERVED_SOCKET):
        return False
    return OWNER.start(partial(run, connect))


def _catalogue_only_connection(connect):
    # This background connection must not read or write history/billing tables.
    def authorize(action, table, column, database, trigger):
        if trigger is None:
            if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION):
                return sqlite3.SQLITE_OK
            if database == "main" and table == "admin_settings":
                if action in (sqlite3.SQLITE_READ, sqlite3.SQLITE_INSERT):
                    return sqlite3.SQLITE_OK
                if action == sqlite3.SQLITE_UPDATE and column in ("value_json", "updated_at"):
                    return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    conn = connect()
    conn.set_authorizer(authorize)
    return conn


def _utc(text):
    if not isinstance(text, str):
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _due(state, now):
    if state["lastError"] is not None or not state["rows"] or not any(isinstance(row.get("group"), str) for row in state["rows"]):
        return True
    if any(type(row.get("catalogObservationVersion")) is not int
           or row["catalogObservationVersion"] < OBSERVATION_VERSION for row in state["rows"]):
        return True  # Refresh legacy cached observations once, even when still fresh.
    stamp = _utc(state["fetchedAt"])
    return stamp is None or not timedelta(0) <= now - stamp < MAX_AGE


def _stamp(state):
    return state["revision"], state["fetchedAt"], state["lastError"]


def _read_catalogue(connect):
    with closing(_catalogue_only_connection(connect)) as conn:
        return cache.catalog_state(conn)


def _save_if_current(connect, initial, rows, observed_at):
    with closing(_catalogue_only_connection(connect)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        current = cache.catalog_state(conn)
        if _stamp(initial) != _stamp(current):
            return "superseded"
        cache.save_refreshed(conn, rows, now=observed_at)
    return "refreshed"


async def _finish_db_write(connect, initial, rows, observed_at):
    task = asyncio.create_task(asyncio.to_thread(_save_if_current, connect, initial, rows, observed_at))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Drain the bounded transaction; it may already be committing.
        with suppress(cache.PolzaCatalogError, sqlite3.Error):
            await asyncio.shield(task)
        raise


async def refresh_if_due(connect, fetch=cache.fetch_private_catalog, *, clock=lambda:datetime.now(timezone.utc)):
    # Read and write on worker threads; never hold a transaction during supplier I/O.
    initial = await asyncio.to_thread(_read_catalogue, connect)
    if not _due(initial, clock()):
        return "current"
    try:
        async with asyncio.timeout(20):
            rows = await fetch()
    except (cache.PolzaCatalogError, TimeoutError):
        # Keep the last working snapshot and avoid invalidating valid active
        # paid quotes immediately on a transient *automatic* refresh failure.
        return "retry"
    if not rows:
        return "retry"
    return await _finish_db_write(connect, initial, rows, clock().isoformat())


async def run(connect, *, sleep=asyncio.sleep):
    """One owned task, anonymous existing UDS only, bounded reconnect cadence."""
    while True:
        try:
            state = await refresh_if_due(connect)
        except (cache.PolzaCatalogError, sqlite3.Error):
            state = "retry"
        if state == "retry":
            _LOG.warning("Polza catalogue auto-refresh unavailable; retained the existing snapshot")
        elif state == "refreshed":
            _LOG.info("Polza catalogue auto-refresh completed")
        delay = RETRY_SECONDS if state == "retry" else NORMAL_CHECK_SECONDS
        runtime_health.observe("waiting", timeout=delay + 45, ok=state != "retry")
        await sleep(delay)
