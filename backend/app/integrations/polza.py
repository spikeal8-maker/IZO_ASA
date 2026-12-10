"""Import-safe Polza API transport; RUB costs, fixed endpoints, no live billing."""

from __future__ import annotations

import json
import os
import re
import socket
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx


POLZA_BASE_URL = "https://polza.ai/api/v1"
_POLZA_PRIVATE_BASE_URL = "http://polza-relay.invalid/api/v1"
POLZA_PROVIDER_ID = "polza"
POLZA_PUBLIC_PREFIX = "polza:"
POLZA_CATALOG_SOURCE = "polza:/api/v1/models"
POLZA_PRIVATE_SOCK_ENV = "POLZA_PRIVATE_SOCK_PATH"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
# Documented Polza output cap (polza-ai/docs gaidy/chat-completions.mdx); the
# chat client sends max_tokens explicitly and always within these bounds.
MIN_MAX_TOKENS = 1
MAX_MAX_TOKENS = 512
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
_ERROR_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


class PolzaTransportError(RuntimeError):
    def __init__(self, code: str, *, status_code: int | None = None):
        self.code = code
        self.status_code = status_code
        super().__init__(code)


def _rub_amount(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (str, int, float, Decimal)):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or number < 0 or number > Decimal("1000000000000"):
        return None
    return number


def _upstream_id(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("POLZA_MODEL_INVALID")
    raw = value.removeprefix(POLZA_PUBLIC_PREFIX)
    if ":" in raw or ".." in raw or not _MODEL_ID.fullmatch(raw):
        raise ValueError("POLZA_MODEL_INVALID")
    return raw


def polza_public_model_id(upstream_model_id: str) -> str:
    return POLZA_PUBLIC_PREFIX + _upstream_id(upstream_model_id)


def extract_polza_actual_cost_rub(payload: Any) -> Decimal | None:
    """Parse cost_rub (or its RUB alias cost); missing cost stays unknown."""
    if not isinstance(payload, dict):
        raise PolzaTransportError("POLZA_PAYLOAD_INVALID")
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None
    rub_present = usage.get("cost_rub") is not None
    alias_present = usage.get("cost") is not None
    if not rub_present and not alias_present:
        return None
    rub = _rub_amount(usage.get("cost_rub")) if rub_present else None
    alias = _rub_amount(usage.get("cost")) if alias_present else None
    if (rub_present and rub is None) or (alias_present and alias is None):
        raise PolzaTransportError("POLZA_COST_INVALID")
    if rub_present and alias_present and rub != alias:
        raise PolzaTransportError("POLZA_COST_CONFLICT")
    return rub if rub_present else alias
def _unknown_cost(reason: str) -> dict[str, Any]:
    return {
        "currency": "RUB",
        "status": "unknown",
        "amount": None,
        "charged": False,
        "cacheCostIncluded": False,
        "reason": reason,
    }


def _nonnegative_token_count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def polza_request_cost_rub(*, usage: Any, catalog_row: Any = None) -> dict[str, Any]:
    """Resolve the RUB cost of one chat completion; pure, offline, no billing.

    Contract (documented Polza usage fields: prompt_tokens, completion_tokens,
    total_tokens, cost_rub and its RUB alias cost — polza-ai/docs
    gaidy/chat-completions.mdx):

    - ``usage.cost_rub`` wins as the actual cost; an explicit zero is a valid
      actual zero. Missing cost is never presented as an actual zero.
    - Invalid or conflicting cost fields make the answer ambiguous: the result
      fails closed to unknown and no estimate is computed on top of it.
    - Without an actual cost, a verified RUB per-million catalog price
      (normalized ``parse_polza_models`` row) yields an exact Decimal estimate
      over the documented prompt/completion token counts only. An estimate is
      a display hint, never a charge (``charged`` stays False).
    - The usage payload documents no cache token counters, so cache cost is
      reported as not included, never computed from unknown rates as zero.
    - No exchange rate is invented anywhere; the currency is always RUB.
    """

    if not isinstance(usage, dict):
        return _unknown_cost("usage_invalid")
    try:
        actual = extract_polza_actual_cost_rub({"usage": usage})
    except PolzaTransportError:
        return _unknown_cost("actual_invalid")
    if actual is not None:
        return {
            "currency": "RUB",
            "status": "actual",
            "amount": actual,
            "charged": False,
            "cacheCostIncluded": True,
            "reason": None,
        }
    if (
        not isinstance(catalog_row, dict)
        or catalog_row.get("pricingVerified") is not True
        or str(catalog_row.get("currency") or "").upper() != "RUB"
    ):
        return _unknown_cost("price_unverified")
    input_price = _rub_amount(catalog_row.get("inputPerMillionRub"))
    output_price = _rub_amount(catalog_row.get("outputPerMillionRub"))
    if input_price is None or output_price is None:
        return _unknown_cost("price_unverified")
    prompt_tokens = _nonnegative_token_count(usage.get("prompt_tokens"))
    completion_tokens = _nonnegative_token_count(usage.get("completion_tokens"))
    if prompt_tokens is None or completion_tokens is None:
        return _unknown_cost("usage_tokens_missing")
    amount = (Decimal(prompt_tokens) * input_price + Decimal(completion_tokens) * output_price) / Decimal(1000000)
    return {
        "currency": "RUB",
        "status": "estimate",
        "amount": amount,
        "charged": False,
        "cacheCostIncluded": False,
        "reason": None,
        "basis": {
            "promptTokens": prompt_tokens,
            "completionTokens": completion_tokens,
            "promptPerMillionRub": str(input_price),
            "completionPerMillionRub": str(output_price),
        },
    }


def _text_modalities(model: dict[str, Any]) -> tuple[list[str], list[str]]:
    architecture = model.get("architecture")
    architecture = architecture if isinstance(architecture, dict) else {}
    inputs = architecture.get("input_modalities", model.get("input_modalities"))
    outputs = architecture.get("output_modalities", model.get("output_modalities"))
    def cleaned(raw: Any) -> list[str]:
        if not isinstance(raw, list):
            return []
        return sorted({item.lower() for item in raw if isinstance(item, str) and 1 <= len(item) <= 32})
    return cleaned(inputs), cleaned(outputs)


# Authoritative Polza model types (polza-ai/docs gaidy/models.mdx) mapped to the
# admin display groups. Input modalities never drive the group: a multimodal
# input (e.g. image in a chat model) is not image generation.
_TYPE_GROUPS = {"chat": "text", "image": "image", "video": "video", "audio": "audio",
                "tts": "audio", "stt": "audio", "embedding": "embeddings", "classification": "classification",
                "music": "music", "3d": "3d"}
_OUTPUT_GROUPS = (("embeddings", "embeddings"), ("image", "image"), ("video", "video"),
                  ("audio", "audio"), ("text", "text"))


def _model_type(row: dict[str, Any]) -> str | None:
    """The provider's own type label, kept verbatim for display."""
    value = row.get("type")
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    return cleaned if cleaned and len(cleaned) <= 32 else None


def _catalog_group(model_type: str | None, outputs: list[str]) -> str:
    """Group by the authoritative type; modalities only fill a missing type."""
    if model_type is not None:
        return _TYPE_GROUPS.get(model_type, "other")
    return next((group for modality, group in _OUTPUT_GROUPS if modality in outputs), "other")


def _owned_by(row: dict[str, Any]) -> str | None:
    """Verified manufacturer label from the provider payload, else None."""
    value = row.get("owned_by")
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned if 1 <= len(cleaned) <= 64 else None


def _catalog_date(row: dict[str, Any]) -> str | None:
    """``created`` as a provider catalog date (UTC YYYY-MM-DD), never a release date.

    Garbage, booleans and out-of-range values stay unknown.
    """
    value = row.get("created")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if not 0 < value <= 4102444800:  # year 2100 ceiling
        return None
    try:
        return datetime.fromtimestamp(value, timezone.utc).date().isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def _selected_rub_pricing(model: dict[str, Any]) -> tuple[dict[str, Any], tuple[Decimal, Decimal]] | None:
    """Pick the one trustworthy RUB text-price block, or None (fail closed).

    The documented /v1/models location is ``top_provider.pricing`` with
    RUB-per-million-token prices (polza-ai/docs gaidy/models.mdx and
    api-reference/models/catalog.mdx examples); the top-level ``pricing``
    object is kept as the earlier fixture-shape fallback. A block counts
    only with an explicit RUB currency and both finite non-negative text
    prices. When several locations carry valid but different prices the row
    fails closed instead of silently choosing one; non-RUB (e.g. USD) prices
    are never presented as RUB.
    """

    blocks: list[dict[str, Any]] = []
    top_provider = model.get("top_provider")
    if isinstance(top_provider, dict) and isinstance(top_provider.get("pricing"), dict):
        blocks.append(top_provider["pricing"])
    if isinstance(model.get("pricing"), dict):
        blocks.append(model["pricing"])
    selected: tuple[dict[str, Any], tuple[Decimal, Decimal]] | None = None
    for block in blocks:
        currency = str(block.get("currency") or model.get("currency") or "").upper()
        if currency not in {"RUB", "RUR"}:
            continue
        input_rub = _rub_amount(block.get("prompt_per_million"))
        output_rub = _rub_amount(block.get("completion_per_million"))
        if input_rub is None or output_rub is None:
            continue
        pair = (input_rub, output_rub)
        if selected is None:
            selected = (block, pair)
        elif selected[1] != pair:
            return None
    return selected


def _optional_cache_prices_rub(block: dict[str, Any]) -> tuple[str | None, str | None]:
    """Documented input cache read/write prices, unknown stays unknown."""
    read = _rub_amount(block.get("input_cache_read_per_million"))
    write = _rub_amount(block.get("input_cache_write_per_million"))
    return (str(read) if read is not None else None, str(write) if write is not None else None)


# Documented non-token price units (polza-ai/docs gaidy/models.mdx "Поля
# pricing"), kept exact and never converted into a token price; an unsupported
# unit stays not comparable. Token pair fields are handled by _selected_rub_pricing.
_UNIT_FIELDS = ("per_request", "stt_per_minute", "tts_per_million_characters", "video_per_second")


def _extra_rub_prices(model: dict[str, Any]) -> tuple[list[dict[str, str]] | None, bool]:
    top = model.get("top_provider")
    blocks = [p for p in (top.get("pricing") if isinstance(top, dict) else None, model.get("pricing"))
              if isinstance(p, dict) and str(p.get("currency") or model.get("currency") or "").upper() in {"RUB", "RUR"}]
    conditional = any(p.get("tiers") or p.get("overrides") for p in blocks)
    units = []
    for field in _UNIT_FIELDS:
        prices = [_rub_amount(block.get(field)) for block in blocks]
        if prices and prices[0] is not None and all(price == prices[0] for price in prices):
            units.append({"unit": field, "amount": str(prices[0])})
    return units or None, conditional


def parse_polza_models(payload: Any) -> list[dict[str, Any]]:
    """Normalize model identities; leave unknown/route-specific prices unpriced."""
    if not isinstance(payload, dict):
        raise PolzaTransportError("POLZA_CATALOG_INVALID")
    rows = payload.get("data", payload.get("models"))
    if not isinstance(rows, list):
        raise PolzaTransportError("POLZA_CATALOG_INVALID")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        original = row.get("id")
        try:
            model_id = _upstream_id(original)
        except ValueError:
            continue
        if model_id in seen:
            continue
        seen.add(model_id)
        inputs, outputs = _text_modalities(row)
        selected = _selected_rub_pricing(row)
        input_price, output_price = selected[1] if selected is not None else (None, None)
        priced = selected is not None
        cache_read, cache_write = _optional_cache_prices_rub(selected[0]) if selected is not None else (None, None)
        context = row.get("context_length")
        if context is None:
            top_provider = row.get("top_provider")
            if isinstance(top_provider, dict):
                context = top_provider.get("context_length")
        try:
            context_value = max(0, int(context)) if context is not None and not isinstance(context, bool) else 0
        except (ValueError, TypeError, OverflowError):
            context_value = 0
        name = row.get("name") if isinstance(row.get("name"), str) and row["name"].strip() else model_id
        model_type = _model_type(row)
        quoted_units, conditional = _extra_rub_prices(row)
        result.append({
            "id": polza_public_model_id(model_id),
            "upstreamId": model_id,
            "name": name,
            "provider": POLZA_PROVIDER_ID,
            "supplier": model_id.split("/", 1)[0] if "/" in model_id else "",
            "modelType": model_type,
            "group": _catalog_group(model_type, outputs),
            "ownedBy": _owned_by(row),
            "catalogDate": _catalog_date(row),
            "inputModalities": inputs,
            "outputModalities": outputs,
            "contextLength": context_value,
            "inputPerMillionRub": str(input_price) if priced else None,
            "outputPerMillionRub": str(output_price) if priced else None,
            "inputCacheReadPerMillionRub": cache_read,
            "inputCacheWritePerMillionRub": cache_write,
            "quotedUnits": quoted_units,
            "pricingConditional": conditional,
            "currency": "RUB",
            "pricingVerified": priced,
            "priceSource": POLZA_CATALOG_SOURCE if priced else None,
        })
    result.sort(key=lambda model: (model["name"].casefold(), model["id"]))
    return result


def _safe_error_code(body: bytes) -> str:
    try:
        payload = json.loads(body)
        error = payload.get("error") if isinstance(payload, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        if isinstance(code, str) and _ERROR_CODE.fullmatch(code):
            return "POLZA_" + code
    except (ValueError, TypeError):
        pass
    return "POLZA_HTTP_ERROR"


async def _read_bounded_body(response: httpx.Response) -> bytes:
    """Read the body under the finite byte cap before any parsing.

    Identity encoding is mandatory: a compressed body can inflate past the
    cap while decoding, so any actual non-identity Content-Encoding is
    rejected before the body is consumed and nothing is read. The cap is
    enforced while streaming; the remaining budget is checked before each
    append, so a single oversized chunk cannot extend the buffer past the
    cap. A rejected response closes the stream without draining the
    remainder, instead of buffering the whole body first.
    """
    for token in (response.headers.get("content-encoding") or "").split(","):
        encoding = token.strip().lower()
        if encoding and encoding != "identity":
            raise PolzaTransportError(
                "POLZA_CONTENT_ENCODING_UNSUPPORTED", status_code=response.status_code,
            )
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(data) + len(chunk) > MAX_RESPONSE_BYTES:
            raise PolzaTransportError("POLZA_RESPONSE_TOO_LARGE", status_code=response.status_code)
        data.extend(chunk)
    return bytes(data)


def _private_socket_path(*, required: bool = False) -> str | None:
    path = (os.getenv(POLZA_PRIVATE_SOCK_ENV) or "").strip()
    if not path:
        if required:
            raise ValueError("POLZA_PRIVATE_SOCK_REQUIRED")
        return None
    if not os.path.isabs(path):
        raise ValueError("POLZA_PRIVATE_SOCK_INVALID")
    if not hasattr(socket, "AF_UNIX"):
        raise ValueError("POLZA_PRIVATE_TRANSPORT_UNAVAILABLE")
    return path


def private_transport_from_env() -> httpx.AsyncBaseTransport | None:
    """Optional private transport for the existing authenticated catalog helper."""
    path = _private_socket_path()
    return httpx.AsyncHTTPTransport(uds=path) if path is not None else None

def _unique_chat_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate JSON field")
    return value


async def _json_request(
    method: str,
    endpoint: str,
    *,
    api_key: str,
    json_body: dict[str, Any] | None = None,
    require_private: bool = False,
    timeout_seconds: float = 45.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    if not isinstance(api_key, str) or not api_key.startswith("pza_") or len(api_key) < 8 or len(api_key) > 512:
        raise ValueError("POLZA_API_KEY_INVALID")
    if not 1 <= timeout_seconds <= 600:
        raise ValueError("POLZA_TIMEOUT_INVALID")
    if require_private:
        path = _private_socket_path(required=True)
        if transport is None:
            transport = httpx.AsyncHTTPTransport(uds=path, retries=0, trust_env=False)
        base_url = _POLZA_PRIVATE_BASE_URL  # fixed even for the test transport
    else:
        base_url = POLZA_BASE_URL
        if transport is None:
            transport = private_transport_from_env()
            if transport is not None:
                # The private relay accepts HTTP only on its filesystem socket.
                # Its outbound request still uses HTTPS with certificate validation.
                base_url = _POLZA_PRIVATE_BASE_URL
    headers = {
        "Authorization": f"Bearer {api_key}", "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            async with client.stream(
                method, base_url + endpoint, headers=headers, json=json_body,
            ) as response:
                body = await _read_bounded_body(response)
    except (httpx.HTTPError, OSError):
        raise PolzaTransportError("POLZA_CONNECTION_FAILED") from None
    if response.status_code >= 400 or 300 <= response.status_code < 400:
        raise PolzaTransportError(_safe_error_code(body), status_code=response.status_code)
    try:
        parsed = (json.loads(body, parse_float=Decimal, object_pairs_hook=_unique_chat_fields)
                  if require_private else json.loads(body))
    except (ValueError, InvalidOperation, RecursionError):
        raise PolzaTransportError("POLZA_RESPONSE_INVALID", status_code=response.status_code) from None
    if not isinstance(parsed, dict):
        raise PolzaTransportError("POLZA_RESPONSE_INVALID", status_code=response.status_code)
    return parsed


async def fetch_polza_models(
    *, api_key: str, timeout_seconds: float = 15.0, transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    return parse_polza_models(await _json_request(
        "GET", "/models", api_key=api_key, timeout_seconds=timeout_seconds, transport=transport,
    ))


async def request_polza_chat_completion(
    *,
    api_key: str,
    model_id: str,
    messages: list[dict[str, Any]],
    max_tokens: int,
    timeout_seconds: float = 90.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    upstream = _upstream_id(model_id)
    if not isinstance(messages, list) or not messages or not all(isinstance(item, dict) for item in messages):
        raise ValueError("POLZA_MESSAGES_INVALID")
    if type(max_tokens) is not int or not MIN_MAX_TOKENS <= max_tokens <= MAX_MAX_TOKENS:
        raise ValueError("POLZA_MAX_TOKENS_INVALID")
    payload = await _json_request(
        "POST", "/chat/completions",
        api_key=api_key, require_private=True,
        json_body={"model": upstream, "messages": messages, "stream": False, "max_tokens": max_tokens},
        timeout_seconds=timeout_seconds, transport=transport,
    )
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise PolzaTransportError("POLZA_CHAT_RESPONSE_INVALID")
    # Cost may be unknown even for a valid reply; the receipt owns that distinction.
    return payload
