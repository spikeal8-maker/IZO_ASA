"""Explicit Polza retail eligibility and one fenced text send."""
from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import sqlite3
from typing import Any

from ..integrations.polza import MAX_MAX_TOKENS, _private_socket_path, polza_public_model_id, request_polza_chat_completion
from ..security.secret_store import SecretStoreError
from . import polza_catalog, polza_retail_admin
from .polza_text_attempt_fence import claim_polza_text_attempt
from .polza_text_attempt_receipt import record_polza_text_attempt_receipt
from .polza_text_quote import PolzaTextQuote, quote_polza_text

POLZA_RETAIL_SETTINGS_KEY = polza_retail_admin.RETAIL_SETTINGS_KEY


def polza_is_provider(model_id: Any) -> bool:
    """True for explicit polza:<catalog id> selectors (never a legacy alias)."""
    return str(model_id or "").startswith("polza:")


def _bounded_rate(value: Any) -> str | None:
    return value if isinstance(value, str) and 1 <= len(value) <= 32 else None


def _bounded_cap(value: Any, ceiling: int) -> int | None:
    return value if type(value) is int and 1 <= value <= ceiling else None


def polza_retail_entry(conn: sqlite3.Connection, public_model_id: str, plan: str, *, projection=None) -> dict[str, Any] | None:
    """Read only an enabled rule explicitly granting this plan."""
    try:
        _, document, accepted = projection or polza_retail_admin.price_projection(conn)
    except (polza_retail_admin.PolzaRetailAdminError, polza_catalog.PolzaCatalogError):
        return None
    if accepted is not None and public_model_id not in accepted:
        return None
    entry = document.get(str(public_model_id)) if isinstance(document, dict) else None
    if not isinstance(entry, dict) or entry.get("enabled") is not True:
        return None
    plans = entry.get("plans")
    if not isinstance(plans, list) or str(plan) not in {str(item) for item in plans}:
        return None
    retail_in = _bounded_rate(entry.get("retailInRub"))
    retail_out = _bounded_rate(entry.get("retailOutRub"))
    credit = _bounded_rate(entry.get("creditRub"))
    max_input = _bounded_cap(entry.get("maxInputTokens"), 262144)
    max_output = _bounded_cap(entry.get("maxOutputTokens"), MAX_MAX_TOKENS)
    max_reserve = _bounded_cap(entry.get("maxReserveMilli"), 10**9)
    if retail_in is None or retail_out is None or credit is None:
        return None
    if max_input is None or max_output is None or max_reserve is None:
        return None
    return {
        "retail_in_rub": retail_in, "retail_out_rub": retail_out, "credit_rub": credit,
        "max_input_tokens": max_input, "max_output_tokens": max_output,
        "max_reserve_milli": max_reserve,
    }


def polza_catalog_row(conn: sqlite3.Connection, public_model_id: str) -> dict[str, Any] | None:
    """One catalog row by exact public id; missing or corrupt fails closed."""
    try:
        state = polza_catalog.catalog_state(conn)
        if state["lastError"] is not None:
            return None
    except polza_catalog.PolzaCatalogError:
        return None
    for row in state.get("rows", []):
        if isinstance(row, dict) and str(row.get("id") or "") == public_model_id:
            return row
    return None


def polza_entitlement(conn: sqlite3.Connection, public_model_id: str, plan: str, *, row=None, projection=None) -> dict[str, Any] | None:
    """Resolve the same verified quote for listing and execution."""
    try:
        if polza_public_model_id(public_model_id) != public_model_id:
            return None
    except ValueError:
        return None
    entry = polza_retail_entry(conn, public_model_id, plan, projection=projection)
    if entry is None:
        return None
    catalog_row = row if row is not None else polza_catalog_row(conn, public_model_id)
    if catalog_row is None or not polza_retail_admin.relay_model_allowed(public_model_id,row=catalog_row):
        return None
    try:
        polza_retail_admin.assert_supplier_floor(catalog_row, {
            "retailInRub": entry["retail_in_rub"], "retailOutRub": entry["retail_out_rub"],
        })
        quote = quote_polza_text(
            catalog_row,
            retail_in_rub=entry["retail_in_rub"], retail_out_rub=entry["retail_out_rub"],
            credit_rub=entry["credit_rub"], max_input_tokens=entry["max_input_tokens"],
            max_output_tokens=entry["max_output_tokens"], max_reserve_milli=entry["max_reserve_milli"],
        )
    except (ValueError, polza_retail_admin.PolzaRetailAdminError):
        return None
    return {"entry": entry, "catalog_row": catalog_row, "quote": quote}


def polza_chat_models(conn: sqlite3.Connection, plan: str, *, customer_plans: tuple[str, ...] = (), system_prompt: str = "") -> list[dict[str, Any]]:
    try:
        state = polza_catalog.catalog_state(conn)
        rows = state["rows"] if state["lastError"] is None else []
    except polza_catalog.PolzaCatalogError:
        return []
    try:
        projection = polza_retail_admin.price_projection(conn, catalog=state)
        rules = projection[1] if customer_plans else {}
    except (polza_retail_admin.PolzaRetailAdminError, polza_catalog.PolzaCatalogError):
        return []
    models = []
    for row in rows:
        model_id = row["id"]
        rule = rules.get(model_id, {})
        required_plans = [value for value in customer_plans if value in rule.get("plans", [])]
        if required_plans and rule.get("enabled") is not True:
            continue
        locked = bool(required_plans and plan not in rule.get("plans", []))
        result = polza_entitlement(conn, model_id, required_plans[0] if locked else plan, row=row, projection=projection)
        if result is None:
            continue
        entry, quote = result["entry"], result["quote"]
        if projection[2] is not None and quote.max_input_tokens < polza_input_token_ceiling(
            [{"content": system_prompt}, {"content": "Я"}]
        ):
            continue
        input_credits = quote.retail_in_rub / quote.credit_rub
        output_credits = quote.retail_out_rub / quote.credit_rub
        guide = (f"{input_credits:.8g} осн. / 1 млн входных; {output_credits:.8g} осн. / 1 млн выходных. "
                 f"Бюджет ввода: {min(quote.max_input_tokens, 60_000)}, включая UTF-8 и служебные данные.")
        models.append({"id": model_id, "name": row["name"], "provider": "polza", "available": not locked,
                       **({"requiredPlans": required_plans} if locked else {}),
                       "usageBased": True, "tokenKind": "main", "contextLength": min(quote.max_input_tokens, 60_000),
                       "contextChars": max(0, (min(quote.max_input_tokens, 60_000) - 32) // 4),
                       "inputPerMillionProductTokens": input_credits, "outputPerMillionProductTokens": output_credits,
                       "retailPerMillionProductTokens": max(input_credits, output_credits),
                       "priceGuidance": guide, "description": guide,
                       "inputPerMillionRub": entry["retail_in_rub"], "outputPerMillionRub": entry["retail_out_rub"]})
    return models


def ready_key(read_key, fixture_transport=None) -> str:
    """Check only the dedicated local endpoint; never try a public fallback."""
    if read_key is None:
        return ""
    try:
        path = _private_socket_path(required=True)
        if fixture_transport is None and not stat.S_ISSOCK(os.lstat(path).st_mode):
            return ""
        key = read_key()
    except (SecretStoreError, OSError, ValueError):
        return ""
    return key if type(key) is str and re.fullmatch(r"pza_[A-Za-z0-9_-]{8,508}", key) else ""


def _message_bytes(message: dict[str, Any]) -> int:
    return len(str(message.get("content") or "").encode("utf-8")) + 16


def polza_input_token_ceiling(messages: list[dict[str, Any]]) -> int:
    """Budget one token per content byte plus message framing; never clamp."""
    return sum(map(_message_bytes, messages)) + 32


def fit_polza_history(messages: list[dict[str, Any]], input_cap: int) -> list[dict[str, Any]]:
    """Keep the system, latest user turn and the longest contiguous history that fits."""
    system, latest = messages[0], messages[-1]
    # Stay below the relay's 64 KiB JSON body ceiling, including escaping, and
    # preserve the relay's 64-message limit (system + at most 62 prior + latest).
    input_cap = min(input_cap, 60_000)
    def wire_bytes(turn):
        return len(json.dumps(turn, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
    remaining = input_cap - polza_input_token_ceiling([system, latest])
    wire_remaining = 60_000 - (wire_bytes(system) + wire_bytes(latest) + 2)
    if remaining < 0 or wire_remaining < 0:
        raise ValueError("POLZA_LATEST_TURN_TOO_LARGE")
    start = len(messages) - 1
    for i in range(start - 1, max(0, start - 63), -1):
        turn = messages[i]
        remaining -= _message_bytes(turn)
        wire_remaining -= wire_bytes(turn)
        if remaining < 0 or wire_remaining < 0:
            break
        if turn.get("role") == "user":
            start = i
    return [system, *messages[start:]]


async def run_polza_text(
    *,
    connect: Any,
    user_id: str,
    request_id: str,
    fingerprint: str,
    public_model_id: str,
    messages: list[dict[str, Any]],
    api_key: str,
    quote: PolzaTextQuote,
    timeout_seconds: float = 45.0,
    transport: Any = None,
) -> tuple[str, dict[str, Any]]:
    """Fence, send once and persist the supplier receipt before completion."""
    if not claim_polza_text_attempt(
        connect, user_id=user_id, request_id=request_id,
        fingerprint=fingerprint, public_model_id=public_model_id,
    ):
        raise RuntimeError("POLZA_ATTEMPT_FENCE_DENIED")
    try:
        payload = await request_polza_chat_completion(
            api_key=api_key, model_id=public_model_id, messages=messages,
            max_tokens=quote.max_output_tokens, timeout_seconds=timeout_seconds, transport=transport,
        )
    except (Exception, asyncio.CancelledError):
        record_polza_text_attempt_receipt(
            connect, user_id=user_id, request_id=request_id, fingerprint=fingerprint,
            public_model_id=public_model_id, provider_payload=None,
        )
        raise
    if not record_polza_text_attempt_receipt(
        connect, user_id=user_id, request_id=request_id, fingerprint=fingerprint,
        public_model_id=public_model_id, provider_payload=payload,
    ):
        raise RuntimeError("POLZA_RECEIPT_WRITE_FAILED")
    choices = payload.get("choices")
    message = choices[0].get("message") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    reply = content.strip() if isinstance(content, str) else ""
    if not reply:
        raise RuntimeError("POLZA_EMPTY_REPLY")
    return reply[:8000], payload


def polza_public_failure(exc: BaseException) -> tuple[int, str, str]:
    """Sanitized public (status, detail, error_code); never leaks provider detail."""
    if isinstance(exc, PolzaTransportError):
        return 502, "Платный текстовый сервис временно недоступен. Повторите позже.", "polza_provider_error"
    return 502, "Чат временно недоступен. Повторите позже или обратитесь в поддержку.", "polza_route_error"
