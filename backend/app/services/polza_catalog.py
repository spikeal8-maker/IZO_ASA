"""Read-only Polza catalog refresh over the strict private Unix socket.

The live IZO backend runs with an isolated network and must never reach the
Internet, so the catalog has exactly one transport: a dedicated Unix socket
(``POLZA_CATALOG_UNIX_SOCKET``). Unset means the catalog is offline by
default — a refresh then fails closed with ``POLZA_CATALOG_OFFLINE`` and no
transport is ever built; there is no public URL fallback and no proxy. In
socket mode the refresh is a fresh client, one fixed origin, exactly one
credential-free ``GET /api/v1/models`` (no redirects, no retries, no TCP),
and a bounded identity-encoded body above the measured production response
(782055 bytes, 387 RUB rows). Unknown or unconfirmed prices remain ``null``;
nothing is inferred, published or charged. Persistence reuses
``admin_settings`` and the existing ``parse_polza_models`` normalization.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any

import httpx

from ..integrations.polza import (
    PolzaTransportError,
    parse_polza_models,
)

CATALOG_SETTINGS_KEY = "polza_readonly_catalog_v1"
# Dedicated opt-in seam for the private catalog relay socket. This is NOT the
# authenticated chat/key transport (POLZA_PRIVATE_SOCK_PATH); the catalog is
# always credential-free and never shares a route with paid traffic.
CATALOG_SOCK_ENV = "POLZA_CATALOG_UNIX_SOCKET"
# Fixed origin and path: not configurable, not admin-inputtable, never a URL
# from a client or environment. The .invalid TLD cannot resolve off-socket.
CATALOG_RELAY_URL = "http://polza-relay.invalid/api/v1/models"
CATALOG_MAX_ROWS = 3000
# Above the measured production catalog (782055 bytes, 1Panel 1f8f317) with
# headroom; anything larger fails closed instead of buffering.
CATALOG_MAX_BYTES = 2 * 1024 * 1024
CATALOG_TIMEOUT_SECONDS = 15.0


class PolzaCatalogError(RuntimeError):
    def __init__(self, code: str, *, status_code: int | None = None):
        self.code = code
        self.status_code = status_code
        super().__init__(code)


def catalog_transport() -> httpx.AsyncBaseTransport:
    """The one catalog transport: a dedicated Unix socket, or nothing.

    Unset/empty socket env means offline (fail closed, never the Internet);
    a relative path or a host without AF_UNIX is a configuration error. The
    transport disables retries and environment proxies, and a missing or
    malformed socket surfaces as an ordinary connection failure — there is no
    TCP or HTTPS fallback anywhere in this module.
    """
    path = (os.getenv(CATALOG_SOCK_ENV) or "").strip()
    if not path:
        raise PolzaCatalogError("POLZA_CATALOG_OFFLINE")
    # Socket paths are POSIX by contract; PurePosixPath keeps the check
    # deterministic on every host instead of the platform path rules.
    if not PurePosixPath(path).is_absolute():
        raise PolzaCatalogError("POLZA_CATALOG_SOCK_INVALID")
    if not hasattr(socket, "AF_UNIX"):
        raise PolzaCatalogError("POLZA_CATALOG_TRANSPORT_UNAVAILABLE")
    return httpx.AsyncHTTPTransport(uds=path, retries=0, trust_env=False)


async def _read_catalog_body(response: httpx.Response) -> bytes:
    """Identity-only bounded read under the catalog-specific byte cap."""
    for token in (response.headers.get("content-encoding") or "").split(","):
        encoding = token.strip().lower()
        if encoding and encoding != "identity":
            raise PolzaTransportError(
                "POLZA_CONTENT_ENCODING_UNSUPPORTED", status_code=response.status_code,
            )
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(data) + len(chunk) > CATALOG_MAX_BYTES:
            raise PolzaTransportError("POLZA_RESPONSE_TOO_LARGE", status_code=response.status_code)
        data.extend(chunk)
    return bytes(data)


async def fetch_private_catalog(
    *, timeout_seconds: float = CATALOG_TIMEOUT_SECONDS,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    """Exactly one credential-free GET of the fixed catalog URL over the socket.

    No Authorization header is ever attached, redirects and retries fail
    closed, and the injected ``transport`` seam exists only for hermetic tests
    that drive this same code path; production always uses ``catalog_transport``.
    """
    if not 1 <= timeout_seconds <= 600:
        raise PolzaCatalogError("POLZA_CATALOG_TIMEOUT_INVALID")
    if transport is None:
        transport = catalog_transport()
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            async with client.stream(
                "GET", CATALOG_RELAY_URL,
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            ) as response:
                body = await _read_catalog_body(response)
    except PolzaTransportError as exc:
        raise PolzaCatalogError(exc.code, status_code=exc.status_code) from None
    except (httpx.HTTPError, OSError):
        raise PolzaCatalogError("POLZA_CATALOG_UNREACHABLE") from None
    if response.status_code >= 400 or 300 <= response.status_code < 400:
        raise PolzaCatalogError("POLZA_CATALOG_HTTP_ERROR", status_code=response.status_code)
    try:
        parsed = json.loads(body)
    except ValueError:
        raise PolzaCatalogError("POLZA_CATALOG_INVALID") from None
    try:
        rows = parse_polza_models(parsed)
    except PolzaTransportError:
        raise PolzaCatalogError("POLZA_CATALOG_INVALID") from None
    if len(rows) > CATALOG_MAX_ROWS:
        raise PolzaCatalogError("POLZA_CATALOG_TOO_LARGE")
    # Keep one strict normalized video profile from the same anonymous refresh.
    from .polza_video_sale import enrich_catalog
    from .polza_catalog_supplier_rates import with_catalog_supplier_rates
    from .polza_studio import enrich
    from . import polza_auto_prices as auto
    if auto.enabled():
        rows = auto.unambiguous(parsed, rows)
    return enrich(parsed, with_catalog_supplier_rates(parsed, enrich_catalog(parsed, rows)))


def _empty_state() -> dict[str, Any]:
    return {"revision": 0, "fetchedAt": None, "lastError": None, "rows": []}


def _valid_state(value: Any) -> dict[str, Any] | None:
    if (
        not isinstance(value, dict)
        or set(value) != {"revision", "fetchedAt", "lastError", "rows"}
        or type(value["revision"]) is not int
        or not 0 <= value["revision"] < 2**53 - 1
        or not isinstance(value["rows"], list)
        or len(value["rows"]) > CATALOG_MAX_ROWS
        or not all(isinstance(row, dict) for row in value["rows"])
    ):
        return None
    fetched = value["fetchedAt"]
    if fetched is not None and (not isinstance(fetched, str) or not fetched):
        return None
    error = value["lastError"]
    if error is not None and (
        not isinstance(error, dict) or set(error) != {"at", "code"}
        or not isinstance(error["at"], str) or not isinstance(error["code"], str)
    ):
        return None
    return value


def catalog_state(conn: sqlite3.Connection) -> dict[str, Any]:
    """Last good catalog with its provenance; corrupt state fails closed."""
    row = conn.execute(
        "SELECT value_json FROM admin_settings WHERE key = ?", (CATALOG_SETTINGS_KEY,)
    ).fetchone()
    if row is None:
        return _empty_state()
    try:
        state = _valid_state(json.loads(row[0]))
    except ValueError:
        state = None
    if state is None:
        raise PolzaCatalogError("POLZA_CATALOG_SETTINGS_UNAVAILABLE", status_code=503)
    return state


def _persist(conn: sqlite3.Connection, state: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO admin_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
        (CATALOG_SETTINGS_KEY, json.dumps(state, separators=(",", ":"), ensure_ascii=False),
         datetime.now(timezone.utc).isoformat()),
    )


def save_refreshed(conn: sqlite3.Connection, rows: list[dict[str, Any]], *, now: str) -> dict[str, Any]:
    """Commit the fresh snapshot atomically; the caller owns the transaction."""
    from .polza_catalog_access import remember_removed
    old = catalog_state(conn)
    remember_removed(conn, old, rows)
    state = {
        "revision": old["revision"] + 1,
        "fetchedAt": now,
        "lastError": None,
        "rows": rows,
    }
    _persist(conn, state)
    return state


def record_refresh_failure(conn: sqlite3.Connection, code: str, *, now: str) -> dict[str, Any]:
    """Keep the last good snapshot; only the failure provenance changes."""
    state = {**catalog_state(conn), "lastError": {"at": now, "code": code}}
    _persist(conn, state)
    return state
