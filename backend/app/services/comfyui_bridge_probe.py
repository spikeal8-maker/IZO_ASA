"""Canonical private-bridge probe contract for enrolled ComfyUI sources.

Measured production contract (1Panel 50ceac5): the canonical normalized
/object_info deliberately returns EMPTY objects for the loader nodes, and the
exact pinned FLUX.2 4B assets live in the separate read-only /flux_klein/models
list. Only this recognized shape may consult the second list, and any list
drift, outage, redirect, HTTP error or non-JSON response fails closed; the
aggregate stays at two short read-only GETs with no environment proxies.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

import httpx

# The approved pinned 4B kit. The three lists must match exactly; extra bridge
# keys in the response are tolerated, any drift in these lists is not.
CANONICAL_FLUX_KLEIN_MODELS: dict[str, list[str]] = {
    "diffusion_models": ["flux-2-klein-4b-fp8.safetensors"],
    "text_encoders": ["qwen_3_4b.safetensors"],
    "vaes": ["flux2-vae.safetensors"],
}
_CANONICAL_LOADER_NODES = ("CLIPLoader", "UNETLoader", "VAELoader")


def canonical_shape(payload: dict[str, Any]) -> bool:
    """Recognized canonical bridge shape: loader nodes are exactly empty objects."""
    return all(payload.get(name) == {} for name in _CANONICAL_LOADER_NODES)


async def probe_canonical_bridge(
    source_id: str, label: str, base_url: str, started: float, timeout: float,
    *, transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Second read-only GET of the approved /flux_klein/models list; fail closed.

    The caller owns the fresh-probe cache; this helper only reports the verdict.
    """

    try:
        async with httpx.AsyncClient(
            timeout=timeout, follow_redirects=False, trust_env=False, transport=transport,
        ) as client:
            response = await client.get(f"{base_url}/flux_klein/models")
    except Exception as exc:
        return {
            "ok": False,
            "sourceId": source_id,
            "detail": f"Канонический мост источника «{label}» не отвечает на /flux_klein/models ({type(exc).__name__}). Проверьте приватный маршрут и повторите проверку.",
        }
    if 300 <= response.status_code < 400:
        return {
            "ok": False,
            "sourceId": source_id,
            "detail": f"Источник «{label}» перенаправляет запрос (/flux_klein/models → HTTP {response.status_code}). Разрешены только прямые приватные маршруты без редиректов.",
        }
    if response.status_code >= 400:
        return {
            "ok": False,
            "sourceId": source_id,
            "detail": f"Источник «{label}» ответил ошибкой HTTP {response.status_code} на /flux_klein/models. Проверьте состояние источника и повторите проверку.",
        }
    try:
        payload = response.json()
    except ValueError:
        return {"ok": False, "sourceId": source_id, "detail": f"Источник «{label}» вернул не-JSON на /flux_klein/models. Проверьте, что по адресу работает канонический мост ComfyUI."}
    expected = ", ".join(f"{key}: {value[0]}" for key, value in CANONICAL_FLUX_KLEIN_MODELS.items())
    if not (isinstance(payload, dict) and all(payload.get(key) == value for key, value in CANONICAL_FLUX_KLEIN_MODELS.items())):
        return {
            "ok": False,
            "sourceId": source_id,
            "detail": f"Проверка не пройдена: канонический список /flux_klein/models источника «{label}» не совпадает с утверждённым комплект FLUX.2 4B. Ожидается точное соответствие ({expected}).",
        }
    return {
        "ok": True,
        "sourceId": source_id,
        "detail": "Нативные узлы ComfyUI и утверждённые модели FLUX.2 4B подтверждены (канонический мост). Можно сохранять.",
        "latencyMs": int((time.monotonic() - started) * 1000),
        "checkedAt": datetime.now(timezone.utc).isoformat(),
    }
