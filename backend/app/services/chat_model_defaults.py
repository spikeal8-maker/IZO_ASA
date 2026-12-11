"""Default-model and main-system-prompt rules for the phone chat.

The chat name («ИЗО Чат») is a product surface, not a model row: the public
catalog must present one model per real id, unnamed requests must resolve to
the real configured default, and a fallback must never land silently on a
paid model. This module owns those rules so the router and the settings
normalizer share one authority.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import HTTPException

# Stable public alias of the built-in local chat. Historical threads and
# stored chatModelId values depend on it and must keep resolving forever.
LOCAL_CHAT_ALIAS = "local:izo-chat"
# Prefix of a real local model served by the opt-in llama.cpp runtime.
LLAMA_CHAT_PREFIX = "llama:"
# The admin main system prompt is a bounded prompt, never an unbounded
# configuration blob: control characters are folded and the length capped.
SYSTEM_PROMPT_MAX_CHARS = 4000
_LLAMA_TECHNICAL_MAX_CHARS = 200
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_WHITESPACE = re.compile(r"\s")


def normalize_system_prompt(value: Any) -> str:
    """Bound the admin main system prompt. Empty means "use the built-in"."""
    if not isinstance(value, str):
        return ""
    cleaned = _CONTROL_CHARS.sub(" ", value).strip()
    return cleaned[:SYSTEM_PROMPT_MAX_CHARS]


def admin_system_prompt(config: dict[str, Any] | None) -> str:
    """The configured admin prompt, bounded, or an empty string."""
    if not isinstance(config, dict):
        return ""
    return normalize_system_prompt(config.get("systemPrompt"))


def _is_llama_default(candidate: str) -> bool:
    if not candidate.startswith(LLAMA_CHAT_PREFIX):
        return False
    technical = candidate[len(LLAMA_CHAT_PREFIX):].strip()
    if not technical or len(technical) > _LLAMA_TECHNICAL_MAX_CHARS:
        return False
    return not (_CONTROL_CHARS.search(technical) or _WHITESPACE.search(technical))


def normalize_default_model(value: Any, *, local_enabled: bool, enabled_api: list[str]) -> str:
    """Validate the admin-chosen main text model.

    An explicit default may be the local alias, a real llama.cpp model or an
    enabled API model. When the stored value no longer resolves, the fallback
    goes only to the local alias — never to a paid model. When the local chat
    is off entirely the default stays empty so unnamed requests fail loudly
    instead of being silently routed to a paid provider.
    """
    candidate = str(value or "").strip()
    allowed = ((LOCAL_CHAT_ALIAS,) if local_enabled else ()) + tuple(enabled_api)
    if candidate.startswith("polza:"):
        from ..integrations.polza import polza_public_model_id
        try:
            if polza_public_model_id(candidate) == candidate:
                return candidate  # Runtime still requires explicit plan/price and private route.
        except ValueError:
            pass
    if candidate and (candidate in allowed or _is_llama_default(candidate)):
        return candidate
    return LOCAL_CHAT_ALIAS if local_enabled else ""


def is_local_public_model(model_id: str, *, provider: str | None = None) -> bool:
    """True for catalog rows that are local chat options (alias or llama)."""
    if provider is not None and str(provider) != "local":
        return False
    value = str(model_id or "")
    return value == LOCAL_CHAT_ALIAS or value.startswith(LLAMA_CHAT_PREFIX)

_SEARCH_KEYS = {"enabled", "maxResults", "allowedDomains", "blockedDomains"}
_SEARCH_DOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_SEARCH_TLD = re.compile(r"(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})\Z")
_SEARCH_LOCAL = {"localhost", "local", "localdomain", "internal", "home", "lan", "test", "invalid", "example", "onion"}


def _search_domains(value: Any, *, strict: bool) -> list[str]:
    if not isinstance(value, list) or len(value) > 16:
        if strict:
            raise ValueError("invalid domain list")
        return []
    result = []
    for item in value:
        host = item.strip().lower().removesuffix(".") if isinstance(item, str) else ""
        labels = host.split(".")
        valid = (
            2 <= len(labels) and len(host) <= 253 and labels[-1] not in _SEARCH_LOCAL
            and _SEARCH_TLD.fullmatch(labels[-1]) and all(_SEARCH_DOMAIN.fullmatch(label) for label in labels)
        )
        if not valid:
            if strict:
                raise ValueError("invalid public domain")
            continue
        if host not in result:
            result.append(host)
    return result


def normalize_web_search(value: Any, *, strict: bool = False) -> dict[str, Any]:
    """Normalize the admin preference; this never implies socket readiness."""
    if strict and (not isinstance(value, dict) or set(value) != _SEARCH_KEYS):
        raise ValueError("invalid web search shape")
    settings = value if isinstance(value, dict) else {}
    enabled = settings.get("enabled")
    limit = settings.get("maxResults")
    valid_limit = type(limit) is int and 1 <= limit <= 5
    if strict and (not isinstance(enabled, bool) or not valid_limit):
        raise ValueError("invalid web search preference")
    return {
        "enabled": enabled if isinstance(enabled, bool) else True,
        "maxResults": limit if valid_limit else 5,
        "allowedDomains": _search_domains(settings.get("allowedDomains"), strict=strict),
        "blockedDomains": _search_domains(settings.get("blockedDomains"), strict=strict),
    }


def save_admin_chat_defaults(
    connect: Callable[[], sqlite3.Connection],
    patch: dict[str, Any],
    normalize: Callable[[Any], dict[str, Any]],
) -> dict[str, Any]:
    """Update only supplied fields against the latest document without provider I/O."""
    allowed = {"defaultModel", "systemPrompt", "webSearch"}
    if not patch or patch.keys() - allowed or any(not isinstance(value, str) for key, value in patch.items() if key != "webSearch"):
        raise HTTPException(422, "INVALID_CHAT_DEFAULTS_PATCH")
    updates = dict(patch)
    if "webSearch" in updates:
        try:
            updates["webSearch"] = normalize_web_search(updates["webSearch"], strict=True)
        except ValueError as exc:
            raise HTTPException(422, "INVALID_WEB_SEARCH_POLICY") from exc
    now = datetime.now(timezone.utc).isoformat()
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT value_json FROM admin_settings WHERE key = 'assistant_models'").fetchone()
        try:
            stored = json.loads(row[0]) if row else {}
        except (ValueError, TypeError) as exc:
            raise HTTPException(409, "INVALID_ASSISTANT_SETTINGS_RECORD") from exc
        if not isinstance(stored, dict) or not isinstance(stored.get("chat", {}), dict):
            raise HTTPException(409, "INVALID_ASSISTANT_SETTINGS_RECORD")
        chat = dict(stored.get("chat", {}))
        if "defaultModel" in patch:
            current = normalize(stored)["chat"]
            requested = patch["defaultModel"].strip()
            selected = normalize_default_model(
                requested, local_enabled=current.get("localEnabled") is not False,
                enabled_api=current.get("enabledApiModels") or [],
            )
            if requested and selected != requested:
                raise HTTPException(422, "CHAT_DEFAULT_MODEL_UNAVAILABLE")
            chat["defaultModel"] = selected
        if "systemPrompt" in patch:
            chat["systemPrompt"] = normalize_system_prompt(patch["systemPrompt"])
        if "webSearch" in updates:
            chat["webSearch"] = updates["webSearch"]
        stored["chat"] = chat
        conn.execute(
            """INSERT INTO admin_settings (key, value_json, updated_at) VALUES ('assistant_models', ?, ?)
               ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
            (json.dumps(stored, ensure_ascii=False), now),
        )
    return {"ok": True, "key": "assistant_chat_defaults", "settings": {key: chat[key] for key in patch}}
