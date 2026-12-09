"""Read-only Polza key status and balance. No paid inference requests."""

from __future__ import annotations

import json
import os
import re
from decimal import Decimal
from typing import Any

import httpx

KEY_URL = "https://polza.ai/api/v1/key"
BALANCE_URL = "https://polza.ai/api/v2/balance"
RELAY_SOCKET = "/run/izo-polza/polza.sock"
RELAY_ORIGIN = "http://localhost"
MAX_RESPONSE_BYTES = 16_384
RUB_STRING = re.compile(r"-?(?:0|[1-9][0-9]{0,15})(?:\.[0-9]{1,8})?")


async def _read(client: httpx.AsyncClient, url: str, key: str) -> tuple[dict, str | None]:
    try:
        async with client.stream("GET", url, headers={"Authorization": f"Bearer {key}"}) as response:
            if response.status_code != 200:
                return {}, {
                    400: "KEY_REJECTED", 401: "KEY_REJECTED",
                    403: "ACCESS_DENIED", 429: "RATE_LIMITED",
                }.get(response.status_code, "PROVIDER_UNAVAILABLE")
            data = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=4096):
                if len(data) + len(chunk) > MAX_RESPONSE_BYTES:
                    return {}, "INVALID_RESPONSE"
                data.extend(chunk)
            decoded = json.loads(data, parse_float=Decimal, parse_int=Decimal)
            if not isinstance(decoded, dict) or decoded.get("error") is not None:
                return {}, "INVALID_RESPONSE"
            return decoded, None
    except (ValueError, RecursionError):
        return {}, "INVALID_RESPONSE"
    except httpx.HTTPError:
        return {}, "PROVIDER_UNAVAILABLE"


def _key_stats(value: dict) -> dict[str, str | None] | None:
    stats: dict[str, str | None] = {}
    for name in ("limit", "limit_remaining", "usage", "usage_daily", "usage_weekly", "usage_monthly"):
        number = value.get(name)
        if name in {"limit", "limit_remaining"} and name in value and number is None:
            stats[name] = None
        elif (isinstance(number, Decimal) and number.is_finite() and 0 <= number < 10**16
              and number.as_tuple().exponent >= -8):
            stats[name] = format(number, "f")
        else:
            return None
    return stats


async def check_polza_key(
    key: str, *, transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    profile = os.environ.get("IZO_POLZA_ADMIN_RELAY", "")
    if profile not in ("", "required"):
        return {"verified": False, "reason": "PROVIDER_UNAVAILABLE"}
    key_url, balance_url = KEY_URL, BALANCE_URL
    if profile == "required":
        transport = transport if transport is not None else httpx.AsyncHTTPTransport(
            uds=RELAY_SOCKET, retries=0, trust_env=False,
        )
        key_url = RELAY_ORIGIN + "/api/v1/key"
        balance_url = RELAY_ORIGIN + "/api/v2/balance"
    async with httpx.AsyncClient(
        timeout=8, follow_redirects=False, trust_env=False, transport=transport,
    ) as client:
        value, reason = await _read(client, key_url, key)
        stats = _key_stats(value)
        if stats is None:
            return {"verified": False, "reason": reason or "INVALID_RESPONSE"}
        verified: dict[str, Any] = {"verified": True, "keyUsageRub": stats}
        value, reason = await _read(client, balance_url, key)
        balance = {
            name: number for name in ("amount", "available", "reservedAmount", "spentAmount")
            if isinstance(number := value.get(name), str) and RUB_STRING.fullmatch(number)
        }
        if not {"amount", "available"} <= balance.keys():
            return {**verified, "balanceReason": reason or "INVALID_RESPONSE"}
        return {**verified, "balanceRub": balance}
