"""Durable, administrator-only OpenRouter runtime availability state."""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from uuid import uuid4


SETTINGS_KEY = "openrouter_runtime_availability"
BLOCKING_STATES = frozenset({"billing_blocked", "authorization_blocked"})
SERVICE_ERROR_STATE = "service_error"
ADMISSION_FAILURE_CODES = frozenset({401, 402, 403, 429, 500, 502, 503, 504})
# Bounded probe cooldown: one-hour cached catalog must never be blind-expired
# against the provider; recovery only after this short window, single probe.
RECOVERY_COOLDOWN_SECONDS = 30.0


def strict_nonnegative_price(value: Any) -> float | None:
    """Nonnegative finite numeric price only; reject bool, None, str, inf, nan."""
    if value is None or isinstance(value, bool) or isinstance(value, str):
        return None
    if isinstance(value, (int, float)):
        try:
            result = float(value)
        except OverflowError:
            return None
        return result if math.isfinite(result) and result >= 0 else None
    return None


def confirmed_spendable_key(status: Any) -> bool:
    if not isinstance(status, dict) or status.get("ok") is not True or status.get("configured") is not True:
        return False
    runtime = status.get("availability")
    if isinstance(runtime, dict) and runtime.get("state") in BLOCKING_STATES | {SERVICE_ERROR_STATE}:
        return False
    wallet, key = status.get("credits"), status.get("data")
    funds = strict_nonnegative_price(wallet.get("calculated_balance")) if isinstance(wallet, dict) and wallet.get("ok") is True else None
    limit = key.get("limit_remaining") if isinstance(key, dict) else None
    left = strict_nonnegative_price(limit)
    return funds is not None and funds > 0 and (limit is None or (left is not None and left > 0))


def _priced_rows(rows: Any) -> dict[str, tuple[dict[str, Any], float, float]]:
    priced = {}
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            continue
        prompt = strict_nonnegative_price(row.get("inputPerMillionUsd"))
        completion = strict_nonnegative_price(row.get("outputPerMillionUsd"))
        if prompt is not None and completion is not None:
            priced[row["id"]] = (row, prompt, completion)
    return priced


def _parse_timestamp(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def _wall_clock() -> float:
    return datetime.now(timezone.utc).timestamp()


def _raw_snapshot(conn: sqlite3.Connection) -> str | None:
    try:
        row = conn.execute("SELECT value_json FROM admin_settings WHERE key = ?", (SETTINGS_KEY,)).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise
        return None
    return row[0] if row is not None else None


def _swap_snapshot(conn: sqlite3.Connection, old: str, new: dict[str, Any], now: str) -> str | None:
    value = json.dumps(new, ensure_ascii=False)
    cursor = conn.execute(
        "UPDATE admin_settings SET value_json = ?, updated_at = ? WHERE key = ? AND value_json = ?",
        (value, now, SETTINGS_KEY, old),
    )
    return value if cursor.rowcount == 1 else None


def _without_probe(snapshot: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in snapshot.items() if name not in ("probeId", "probeUntil")}


async def usable_text_prices(
    fetch_catalog: Callable[[], Any],
    connect: Callable[[], Any] | None,
    *,
    fetch_key_status: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    fetch_fresh_catalog: Callable[[], Any] | None = None,
    clock: Callable[[], float] = _wall_clock,
    require_model: str | None = None,
) -> dict[str, tuple[dict[str, Any], float, float]]:
    """One eligibility check; at most one transient recovery probe per DB."""
    if connect is None:
        try:
            return _priced_rows(await fetch_catalog())
        except Exception:
            return {}
    try:
        with connect() as conn:
            raw = _raw_snapshot(conn)
            snapshot = _decode_snapshot(raw)
        state = snapshot.get("state")
        if state in BLOCKING_STATES:
            return {}
        if state != SERVICE_ERROR_STATE:
            priced = _priced_rows(await fetch_catalog())
            with connect() as conn:
                latest = load_snapshot(conn).get("state")
            return {} if latest in BLOCKING_STATES or latest == SERVICE_ERROR_STATE else priced

        if fetch_key_status is None or fetch_fresh_catalog is None:
            return {}
        priced = await _recover_transient(
            connect, raw, snapshot, lambda: _recovery_probe(fetch_key_status, fetch_fresh_catalog),
            empty={}, clock=clock,
        )
        return priced if require_model is None else {key: value for key, value in priced.items() if key == require_model}
    except Exception:
        return {}


async def _recover_transient(
    connect: Callable[[], Any], raw: str | None, snapshot: dict[str, Any],
    probe: Callable[[], Awaitable[tuple[int, Any]]], *, empty: Any,
    clock: Callable[[], float], still_current: Callable[[], bool] | None = None,
) -> Any:
    failed_at = _parse_timestamp(snapshot.get("lastFailureAt"))
    probe_until = strict_nonnegative_price(snapshot.get("probeUntil")) or 0
    now = clock()
    if raw is None or failed_at is None or now < failed_at + RECOVERY_COOLDOWN_SECONDS or now < probe_until:
        return empty
    # Comparisons share one leased DB row across media and chat; no DB lock during I/O.
    with connect() as conn:
        claim = _swap_snapshot(conn, raw, {**snapshot, "probeId": uuid4().hex, "probeUntil": now + 45}, utc_now())
    if claim is None:
        return empty
    try:
        code, result = await asyncio.wait_for(probe(), timeout=35)
    except Exception:
        code, result = 503, empty
    timestamp = datetime.fromtimestamp(clock(), timezone.utc).isoformat()
    next_snapshot = _without_probe(snapshot)
    if still_current is not None and not still_current():
        # A rotated key does not turn older supplier evidence into readiness or billing failure.
        result = empty
    elif result:
        next_snapshot.update(state="metadata_ready", ready=False)
    else:
        state = "billing_blocked" if code == 402 else "authorization_blocked" if code in {401, 403} else SERVICE_ERROR_STATE
        next_snapshot.update(state=state, ready=False, lastStatusCode=code, lastFailureAt=timestamp)
    with connect() as conn:
        if _swap_snapshot(conn, claim, next_snapshot, timestamp) is None:
            return empty
    return result


async def usable_media_catalogue(
    connect: Callable[[], Any],
    *, read: Callable[[], Awaitable[list[dict[str, Any]]]],
    recover: Callable[[], Awaitable[list[dict[str, Any]]]],
    key_tag: Callable[[], bytes], clock: Callable[[], float] = _wall_clock,
) -> list[dict[str, Any]]:
    """Apply the shared outage recovery lease to verified, non-billable media reads."""
    try:
        tag = key_tag()
        if not tag:
            return []
        # If another modality owns the shared recovery lease, keep this task
        # pending for its authoritative outcome instead of publishing a false outage.
        deadline = asyncio.get_running_loop().time() + 34
        while key_tag() == tag:
            with connect() as conn:
                raw = _raw_snapshot(conn)
                snapshot = _decode_snapshot(raw)
            state = snapshot.get("state")
            if state in BLOCKING_STATES:
                return []
            if state != SERVICE_ERROR_STATE:
                break
            if (strict_nonnegative_price(snapshot.get("probeUntil")) or 0) <= clock():
                async def probe() -> tuple[int, list[dict[str, Any]]]:
                    rows = await recover()
                    return (200 if rows else 503), rows
                rows = await _recover_transient(
                    connect, raw, snapshot, probe, empty=[], clock=clock,
                    still_current=lambda: key_tag() == tag,
                )
                if rows:
                    return rows
                with connect() as conn:
                    latest = load_snapshot(conn)
                if latest.get("state") == SERVICE_ERROR_STATE and not latest.get("probeId"):
                    return []
                continue
            if asyncio.get_running_loop().time() >= deadline:
                return []
            await asyncio.sleep(.2)
        else:
            return []
        rows = await read()
        with connect() as conn:
            state = load_snapshot(conn).get("state")
        return rows if key_tag() == tag and state not in BLOCKING_STATES | {SERVICE_ERROR_STATE} else []
    except Exception:
        return []


async def recovery_key_observation(fetch: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
    """Permit checking fresh supplier metadata after lease; preserve every hard denial."""
    status = await fetch()
    availability = status.get("availability")
    if isinstance(availability, dict) and availability.get("state") == SERVICE_ERROR_STATE:
        return {**status, "availability": {**availability, "state": "checking_metadata"}}
    return status


async def _recovery_probe(
    fetch_key_status: Callable[[], Awaitable[dict[str, Any]]],
    fetch_fresh_catalog: Callable[[], Any],
) -> tuple[int, dict[str, tuple[dict[str, Any], float, float]]]:
    status = await fetch_key_status()
    if not isinstance(status, dict):
        return 503, {}
    code = status.get("status_code")
    if status.get("configured") is not True or status.get("ok") is not True:
        return (code if code in (401, 402, 403) else 503), {}
    credits = status.get("credits")
    if isinstance(credits, dict) and credits.get("ok") is False and credits.get("status_code") == 402:
        return 402, {}
    priced = _priced_rows(await fetch_fresh_catalog())
    return (200 if priced else 503), priced


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_snapshot() -> dict[str, Any]:
    return {
        "state": "unknown",
        "ready": None,
        "lastStatusCode": None,
        "lastFailureAt": None,
        "lastSuccessAt": None,
    }


def _decode_snapshot(raw: str | None) -> dict[str, Any]:
    try:
        stored = json.loads(raw) if raw is not None else None
    except (TypeError, ValueError):
        return default_snapshot()
    if not isinstance(stored, dict):
        return default_snapshot()
    snapshot = {**default_snapshot(), **stored}
    if snapshot.get("state") == SERVICE_ERROR_STATE and snapshot.get("lastStatusCode") not in ADMISSION_FAILURE_CODES:
        snapshot["state"] = "unknown"  # historic request-scoped failures are not outages
    snapshot["ready"] = snapshot.get("state") == "available"
    return snapshot


def load_snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
    return _decode_snapshot(_raw_snapshot(conn))


def _save_snapshot(conn: sqlite3.Connection, snapshot: dict[str, Any], now: str) -> dict[str, Any]:
    normalized = {**default_snapshot(), **snapshot}
    normalized["ready"] = normalized.get("state") == "available"
    try:
        conn.execute(
            """
            INSERT INTO admin_settings (key, value_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (SETTINGS_KEY, json.dumps(normalized, ensure_ascii=False), now),
        )
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise
    return normalized


def record_failure(
    conn: sqlite3.Connection,
    status_code: int,
    *,
    now: str | None = None,
) -> dict[str, Any]:
    """Persist a classified provider failure without retaining provider secrets."""

    timestamp = now or utc_now()
    current = load_snapshot(conn)
    code = int(status_code)
    if code not in ADMISSION_FAILURE_CODES:
        return current  # invalid parameters, unsupported models, and other per-request errors
    if code == 402:
        state = "billing_blocked"
    elif code in {401, 403}:
        state = "authorization_blocked"
    else:
        state = current.get("state") if current.get("state") in BLOCKING_STATES else "service_error"
    return _save_snapshot(
        conn,
        {
            **_without_probe(current),
            "state": state,
            "lastStatusCode": code,
            "lastFailureAt": timestamp,
        },
        timestamp,
    )


def record_success(
    conn: sqlite3.Connection,
    *,
    now: str | None = None,
) -> dict[str, Any]:
    """A completed paid request is authoritative evidence that generation works."""

    timestamp = now or utc_now()
    current = load_snapshot(conn)
    return _save_snapshot(
        conn,
        {
            **_without_probe(current),
            "state": "available",
            "lastStatusCode": 200,
            "lastSuccessAt": timestamp,
        },
        timestamp,
    )


def attach_to_key_status(
    status: dict[str, Any],
    availability: dict[str, Any],
) -> dict[str, Any]:
    """Combine read-only key checks with the last real generation outcome."""

    result = dict(status)
    runtime = {**default_snapshot(), **_without_probe(availability)}
    key_ok = bool(result.get("ok"))
    state = str(runtime.get("state") or "unknown")
    result["availability"] = runtime
    if not key_ok or state in BLOCKING_STATES or state == "service_error":
        result["ready"] = False
    elif state == "available":
        result["ready"] = True
    else:
        result["ready"] = None
    return result


class Runtime:
    """Composition adapter that keeps diagnostic persistence non-fatal."""

    def __init__(self, connect: Callable[[], Any], invalidate: Callable[[], None]) -> None:
        self._connect = connect
        self._invalidate = invalidate

    def snapshot(self) -> dict[str, Any]:
        try:
            with self._connect() as conn:
                return load_snapshot(conn)
        except sqlite3.Error:
            return default_snapshot()

    def attach(self, status: dict[str, Any]) -> dict[str, Any]:
        return attach_to_key_status(status, self.snapshot())

    def record(self, status_code: int) -> None:
        if int(status_code) >= 400 and int(status_code) not in ADMISSION_FAILURE_CODES:
            return  # do not invalidate the key/catalog readiness for request-specific errors
        try:
            with self._connect() as conn:
                if int(status_code) < 400:
                    record_success(conn)
                else:
                    record_failure(conn, status_code)
            self._invalidate()
        except sqlite3.Error:
            return
