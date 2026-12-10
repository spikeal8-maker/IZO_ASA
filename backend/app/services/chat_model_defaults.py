"""Default-model and main-system-prompt rules for the phone chat.

The chat name («ИЗО Чат») is a product surface, not a model row: the public
catalog must present one model per real id, unnamed requests must resolve to
the real configured default, and a fallback must never land silently on a
paid model. This module owns those rules so the router and the settings
normalizer share one authority.
"""

from __future__ import annotations

import re
from typing import Any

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
    if candidate and (candidate in allowed or _is_llama_default(candidate)):
        return candidate
    return LOCAL_CHAT_ALIAS if local_enabled else ""


def is_local_public_model(model_id: str, *, provider: str | None = None) -> bool:
    """True for catalog rows that are local chat options (alias or llama)."""
    if provider is not None and str(provider) != "local":
        return False
    value = str(model_id or "")
    return value == LOCAL_CHAT_ALIAS or value.startswith(LLAMA_CHAT_PREFIX)