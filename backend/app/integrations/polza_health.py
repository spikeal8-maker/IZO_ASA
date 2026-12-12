from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from time import monotonic
from typing import Any

_RUB = re.compile(r"-?(?:0|[1-9][0-9]{0,15})(?:\.[0-9]{1,8})?")
_KEY_VALUES = ("limit", "limit_remaining", "usage", "usage_daily", "usage_weekly", "usage_monthly")
_WALLET_VALUES = ("amount", "available", "reservedAmount", "spentAmount")
_ERRORS = {"KEY_REJECTED", "ACCESS_DENIED", "PROVIDER_UNAVAILABLE", "INVALID_RESPONSE", "RATE_LIMITED"}
_UNCERTAIN = {"BALANCE_UNKNOWN", "PROVIDER_UNAVAILABLE", "INVALID_RESPONSE", "RATE_LIMITED"}


def _money(value: Any) -> str | None:
    return value if isinstance(value, str) and _RUB.fullmatch(value) else None


@dataclass(frozen=True)
class Snapshot:
    status: str
    observed_at: str
    observed_tick: float
    key_verified: bool = False
    usage: tuple[tuple[str, str | None], ...] = ()
    wallet: tuple[tuple[str, str], ...] = ()
    balance_reason: str | None = None

    @property
    def retryable(self) -> bool:
        return self.status == "KEY_CHANGED" or (
            self.status in _UNCERTAIN and self.balance_reason not in {"KEY_REJECTED", "ACCESS_DENIED"}
        )

    def legacy(self, configured: bool) -> dict[str, Any]:
        out: dict[str, Any] = {"configured": configured, "verified": self.key_verified}
        if not self.key_verified:
            out["reason"] = self.status
        if self.key_verified:
            out["keyUsageRub"] = dict(self.usage)
        if self.balance_reason:
            out["balanceReason"] = self.balance_reason
        if self.wallet:
            out["balanceRub"] = dict(self.wallet)
        return out


def _classify(raw: Any, tick: float, when: str) -> Snapshot:
    data = raw if isinstance(raw, dict) else {}
    if data.get("verified") is not True:
        reason = data.get("reason")
        return Snapshot(reason if isinstance(reason, str) and reason in _ERRORS else "INVALID_RESPONSE", when, tick)
    key, wallet = data.get("keyUsageRub"), data.get("balanceRub")
    key = key if isinstance(key, dict) else {}
    wallet = wallet if isinstance(wallet, dict) else {}
    usage = tuple((n, v) for n in _KEY_VALUES if n in key
                  and ((v := _money(key[n])) is not None or (n in ("limit", "limit_remaining") and key[n] is None)))
    amounts = tuple((n, v) for n in _WALLET_VALUES if (v := _money(wallet.get(n))) is not None)
    mut = dict(amounts)
    remain = dict(usage).get("limit_remaining")
    cause = data.get("balanceReason")
    missing_balance = not {"amount", "available"} <= mut.keys()
    detail = cause if isinstance(cause, str) and cause in _ERRORS else "INVALID_RESPONSE"
    if remain is not None and Decimal(remain) <= 0:
        state = "LIMIT_EXHAUSTED"
    elif "limit_remaining" not in dict(usage) or missing_balance:
        state = "BALANCE_UNKNOWN"
    elif Decimal(mut["available"]) <= 0:
        state = "SPENDABLE_ZERO"
    else:
        state = "OK"
    return Snapshot(state, when, tick, True, usage, amounts if not missing_balance else (), detail if missing_balance else None)


class ProviderHealth:
    """One event-loop owner. No database or caller-visible key identifier."""

    def __init__(
        self, *, clock: Callable[[], float] = monotonic,
        wall: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        ttl: float = 90, failure_ttl: float = 20, timeout: float = 18,
    ) -> None:
        self._clock, self._wall = clock, wall
        self._ttl, self._retry, self._timeout = ttl, failure_ttl, timeout
        self._salt = secrets.token_bytes(32)
        self._generation = 0
        self._tag: bytes | None = None
        self._latest: Snapshot | None = None
        self._confirmed: Snapshot | None = None
        self._task: asyncio.Task[Snapshot] | None = None
        self._running: set[asyncio.Task[Snapshot]] = set()

    def invalidate(self) -> None:
        self._generation += 1
        self._tag = None
        self._latest = self._confirmed = None
        self._task = None

    def _identity(self, key: str) -> bytes:
        return hmac.digest(self._salt, key.encode("utf-8"), hashlib.sha256)

    def _stamp(self, reason: str) -> Snapshot:
        return Snapshot(reason, self._wall().isoformat(), self._clock())

    def _is_recent(self, snapshot: Snapshot) -> bool:
        window = self._retry if snapshot.status in _UNCERTAIN else self._ttl
        return 0 <= self._clock() - snapshot.observed_tick < window

    def current(self, key: str) -> Snapshot | None:
        if not key or self._tag != self._identity(key):
            return None
        snap = self._latest
        return snap if snap is not None and self._is_recent(snap) else None

    def allows_new(self, key: str, minimum_rub: Decimal = Decimal(0)) -> bool:
        snap = self.current(key)
        if snap is None or snap.status != "OK":
            return False
        available = Decimal(dict(snap.wallet)["available"])
        remaining = dict(snap.usage).get("limit_remaining")
        if remaining is not None:
            available = min(available, Decimal(remaining))
        return minimum_rub.is_finite() and 0 <= minimum_rub and 0 < available and available >= minimum_rub

    def admin(self, key: str) -> dict[str, Any]:
        matching = bool(key) and self._tag == self._identity(key)
        latest = self._latest if matching else None
        confirmed = self._confirmed if matching else None
        return {
            "configured": bool(key),
            "status": latest.status if latest else "UNCHECKED" if key else "NO_KEY",
            "checkedAt": latest.observed_at if latest else None,
            "stale": latest is None or not self._is_recent(latest) or latest.status in _UNCERTAIN,
            "verified": bool(latest and latest.key_verified),
            "balanceReason": latest.balance_reason if latest else None,
            "keyUsageRub": dict(latest.usage) if latest else {},
            "balanceRub": dict(latest.wallet) if latest else {},
            "lastConfirmedBalanceRub": dict(confirmed.wallet) if confirmed else {},
            "balanceObservedAt": confirmed.observed_at if confirmed else None,
        }

    async def refresh(
        self, get_key: Callable[[], Awaitable[str]], probe: Callable[[str], Awaitable[dict]],
    ) -> Snapshot:
        epoch = self._generation
        key = await get_key()
        tag = self._identity(key) if key else None
        # Another reader can initialize this same key during the secret read.
        # Join that new generation only if both readers identify the same key.
        if epoch != self._generation and (tag is None or tag != self._tag):
            return self._stamp("KEY_CHANGED")
        if not key:
            if self._tag is not None:
                self.invalidate()
            return self._stamp("NO_KEY")
        if tag != self._tag:
            self.invalidate()
            self._tag = tag
        current = self.current(key)
        if current is not None:
            return current
        if self._task is None:
            if len(self._running) >= 2:
                return self._stamp("PROVIDER_UNAVAILABLE")
            task = asyncio.create_task(self._do_probe(self._generation, key, get_key, probe))
            self._task = task
            self._running.add(task)
            task.add_done_callback(self._running.discard)
        return await asyncio.shield(self._task)

    async def _do_probe(
        self, epoch: int, key: str, get_key: Callable[[], Awaitable[str]],
        probe: Callable[[str], Awaitable[dict]],
    ) -> Snapshot:
        try:
            try:
                raw = await asyncio.wait_for(probe(key), self._timeout)
            except Exception:
                raw = {"verified": False, "reason": "PROVIDER_UNAVAILABLE"}
            try:
                same_key = self._identity(await get_key()) == self._identity(key)
            except Exception:
                same_key = False
            if epoch != self._generation or not same_key:
                return self._stamp("KEY_CHANGED")
            result = _classify(raw, self._clock(), self._wall().isoformat())
            self._latest = result
            if result.wallet:
                self._confirmed = result
            return result
        finally:
            if self._task is asyncio.current_task():
                self._task = None


def for_application(state: Any) -> ProviderHealth:
    """Share one cache per app without sharing health across app instances."""
    existing = getattr(state, "izo_polza_provider_health", None)
    if existing is None:
        existing = ProviderHealth()
        state.izo_polza_provider_health = existing
    return existing
