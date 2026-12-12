"""Authenticated phone-chat route and provider routing."""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ...config import load_provider_endpoint_policy
from ...integrations import izo_free_search
from ...integrations.llama_cpp import fetch_llama_cpp_models_status, stream_llama_cpp_chat_message
from ...integrations.ollama import request_ollama_chat_message
from ...integrations.polza_balance import check_polza_key
from ...integrations.polza_health import for_application
from ...integrations.openrouter import (
    extract_openrouter_generation_cost,
    format_openrouter_public_error,
    request_openrouter_chat_completion,
)
from ...services import chat_billing, chat_model_defaults, chat_request_lifecycle, chat_tool_policy, openrouter_availability, phone_chat_history, polza_text_route


PROVIDER_ENDPOINTS = load_provider_endpoint_policy()
PHONE_CHAT_SYSTEM_PROMPT = (
    "Ты — помощник ИЗО АСА. Сегодня {current_date}. Отвечай по-русски, понятно и по существу. "
    "У тебя есть инструменты web_search и generate_image. Сам вызывай web_search, когда пользователь просит "
    "свежую, текущую или проверяемую информацию из интернета. Сам вызывай generate_image, когда пользователь "
    "явно просит создать, нарисовать или сгенерировать изображение. Не вызывай генерацию, если пользователь "
    "только обсуждает идею или просит написать промпт. "
    "Для текущей погоды, новостей, цен и прямой просьбы найти или проверить что-либо в интернете обязательно "
    "используй web_search. Никогда не говори, что у тебя нет интернета, пока не попробовал этот инструмент. "
    "Помогай формулировать идеи для изображений, видео и публикаций, но не утверждай, "
    "что файл или генерация уже созданы, если ты вернул только текст. "
    "Сначала дай прямой ответ. Пиши компактно: обычно 1–3 коротких абзаца или не больше трёх пунктов. "
    "Для погоды начни с одной строки: город, температура и состояние; затем только осадки, ветер и важное предупреждение. "
    "Не делай заголовок ради одного короткого ответа, не пересказывай вопрос и не описывай процесс поиска. "
    "Никогда не показывай JSON, имена полей, аргументы или внутренний результат вызова инструмента. "
    "После вызова инструмента не повторяй длинный промпт и дай только короткое человеческое пояснение. "
    "Если запрос не связан с творчеством, всё равно дай полезный краткий ответ."
)
PHONE_CHAT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Найти в интернете актуальную информацию и источники. Использовать для свежих фактов, новостей, цен, расписаний и проверки сведений.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Точный поисковый запрос на языке пользователя"},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_image",
            "description": "Запустить реальную генерацию изображения в ИЗО АСА, когда пользователь прямо просит создать изображение.",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "Подробное описание изображения без служебных комментариев"},
                    "aspect_ratio": {"type": "string", "enum": ["1:1", "9:16", "16:9", "3:2"], "description": "Формат изображения"},
                },
                "required": ["prompt"],
                "additionalProperties": False,
            },
        },
    },
]
_phone_chat_semaphore = asyncio.Semaphore(
    max(1, min(8, int(os.getenv("PHONE_CHAT_CONCURRENCY", "3"))))
)


class PhoneChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class PhoneChatRequest(BaseModel):
    messages: list[PhoneChatTurn] = Field(min_length=1, max_length=100)
    route: Literal["auto", "local", "api"] = "auto"
    toolChoice: Literal["auto", "web_search", "generate_image"] = "auto"
    modelId: str | None = Field(default=None, max_length=200)
    requestId: str = Field(default_factory=lambda: uuid.uuid4().hex, min_length=8, max_length=100, pattern=r"^[A-Za-z0-9._:-]+$")
    images: list[str] = Field(default_factory=list, max_length=4)
    threadId: str | None = Field(default=None, min_length=8, max_length=64, pattern=r"^[a-fA-F0-9]+$")


class PhoneChatThreadCreate(BaseModel):
    title: str = Field(default="Новый чат", max_length=80)
    chatModelId: str = Field(default="local:izo-chat", max_length=200)
    imageModelId: str | None = Field(default=None, max_length=200)
    videoModelId: str | None = Field(default=None, max_length=200)
    contextChars: int = Field(default=60000, ge=4000, le=240000)


class PhoneChatThreadUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=80)
    chatModelId: str | None = Field(default=None, max_length=200)
    imageModelId: str | None = Field(default=None, max_length=200)
    videoModelId: str | None = Field(default=None, max_length=200)
    contextChars: int | None = Field(default=None, ge=4000, le=240000)


class PhoneChatToolsUpdate(BaseModel):
    tools: list[dict[str, Any]] = Field(default_factory=list, max_length=8)


@dataclass(frozen=True)
class PhoneChatDependencies:
    require_trusted_user: Callable[[Request], dict[str, Any]]
    assistant_models_config: Callable[[], dict[str, Any]]
    openrouter_headers: Callable[[], dict[str, str]]
    record_openrouter_availability: Callable[[int], None]
    record_event: Callable[..., None]
    openrouter_text_models: Callable[[], Any]
    request_lifecycle: chat_request_lifecycle.ChatRequestLifecycle | None
    connect_db: Callable[[], Any] | None = None
    usd_rub_snapshot: Callable[[], dict[str, Any]] | None = None
    openrouter_economy: Callable[[], dict[str, float]] | None = None
    # Recovery probe seam: the authenticated read-only key check (force=True).
    # None keeps the pre-recovery behavior for callers without the seam.
    openrouter_key_status: Callable[[], Any] | None = None
    openrouter_recovery_catalog: Callable[[], Any] | None = None
    openrouter_picker_key_status: Callable[[], Any] | None = None
    openrouter_picker_key_tag: Callable[[], bytes] | None = None
    public_tariff_settings: Callable[[], dict[str, Any]] | None = None
    # Polza paid-text seams: the key reader and the transport seam. Tests inject
    # a fixture transport; production reads the secret store and the private socket.
    polza_api_key: Callable[[], str] | None = None
    polza_transport: Callable[[], Any] | None = None
    polza_health_probe: Callable[[str], Awaitable[dict]] = check_polza_key


def _chat_config(deps: PhoneChatDependencies) -> dict[str, Any]:
    config = deps.assistant_models_config()
    return config.get("chat") if isinstance(config.get("chat"), dict) else config["improve"]


# Opt-in local llama.cpp chat runtime. The destination is fixed by the
# deployment environment (LLAMA_CPP_BASE_URL, loopback by default) and is
# never taken from a request, header or user-supplied URL.
LLAMA_CHAT_PREFIX = "llama:"
LLAMA_CHAT_PROVIDER = "llama-cpp"


def _llama_cpp_chat_enabled(config: dict[str, Any]) -> bool:
    return (
        config.get("enabled") is not False
        and config.get("localEnabled") is not False
        and os.getenv("LLAMA_CPP_CHAT_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}
    )


def _sse_frame(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _single_event(frame: str):
    async def generate():
        yield frame

    return generate()


def _stream_response(body: Any) -> StreamingResponse:
    return StreamingResponse(
        body,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _resolve_phone_chat_model(req: PhoneChatRequest, config: dict[str, Any], plan: str | None = None) -> tuple[str, str, str, float, str]:
    published_api = {
        str(value) for value in config.get("publishedApiModels", config.get("enabledApiModels", []))
        if str(value).strip()
    }
    enabled_api = [str(value) for value in config.get("enabledApiModels", []) if str(value).strip()]
    selected = str(req.modelId or "").strip()
    if not selected:
        if req.route == "local":
            selected = "local:izo-chat"
        elif req.route == "api":
            selected = enabled_api[0] if enabled_api else str(config.get("apiModel") or "")
        else:
            selected = str(config.get("defaultModel") or "local:izo-chat")
    if selected == "local:izo-chat":
        if config.get("enabled") is False or config.get("localEnabled") is False:
            raise ValueError("Локальная модель чата сейчас отключена.")
        return selected, "local", str(config.get("localModel") or "gemma4:12b"), 0.0, "free"
    if selected.startswith(LLAMA_CHAT_PREFIX):
        if not _llama_cpp_chat_enabled(config):
            raise ValueError("Локальный маршрут llama.cpp сейчас отключён.")
        technical = selected[len(LLAMA_CHAT_PREFIX):].strip()
        if not technical:
            raise ValueError("Эта модель чата сейчас недоступна.")
        return selected, LLAMA_CHAT_PROVIDER, technical, 0.0, "free"
    # Polza explicit provider: polza:<model_id>. Never falls into legacy API/OpenRouter.
    if selected.startswith("polza:"):
        raise ValueError("Модель Polza должна быть выбрана явно и доступна только на тарифе с поддержкой Polza.")
    if config.get("enabled") is False or selected not in published_api or selected not in enabled_api:
        raise ValueError("Эта модель чата сейчас недоступна.")
    if plan is not None:
        tier_access = config.get("apiTierAccess") if isinstance(config.get("apiTierAccess"), dict) else {}
        allowed = set(enabled_api) if str(plan).lower() == "admin" else {str(value) for value in tier_access.get(str(plan).lower(), []) if str(value).strip()}
        if selected not in allowed:
            raise ValueError("Эта модель недоступна на вашем тарифе. Выберите другую модель.")
    costs = config.get("apiTokenCosts") if isinstance(config.get("apiTokenCosts"), dict) else {}
    return selected, "api", selected, float(costs.get(selected) or 0.1), "main"


def _phone_chat_image_payloads(images: list[str]) -> list[tuple[str, str]]:
    if sum(len(value) for value in images) > 12_000_000:
        raise ValueError("Вложения чата слишком большие.")
    normalized: list[tuple[str, str]] = []
    for value in images:
        match = re.fullmatch(
            r"data:image/(jpeg|jpg|png|webp);base64,([A-Za-z0-9+/=\r\n]+)",
            value.strip(),
            flags=re.IGNORECASE,
        )
        if not match:
            raise ValueError("Чат принимает изображения JPEG, PNG или WebP.")
        media_type = "jpeg" if match.group(1).lower() == "jpg" else match.group(1).lower()
        normalized.append((media_type, re.sub(r"\s+", "", match.group(2))))
    return normalized


def _phone_chat_history(req: PhoneChatRequest) -> list[dict[str, Any]]:
    remaining = 60000
    selected: list[dict[str, Any]] = []
    for turn in reversed(req.messages):
        content = turn.content.strip()
        if selected and len(content) > remaining:
            break
        selected.append({"role": turn.role, "content": content[-remaining:]})
        remaining -= min(remaining, len(content))
        if remaining <= 0:
            break
    return list(reversed(selected))


def _system_prompt(config: dict[str, Any] | None = None) -> str:
    """The single system message: the bounded admin prompt when set, else the built-in."""
    admin_prompt = chat_model_defaults.admin_system_prompt(config)
    if admin_prompt:
        return admin_prompt
    return PHONE_CHAT_SYSTEM_PROMPT.format(current_date=date.today().isoformat())


def _required_web_query(req: PhoneChatRequest) -> str:
    """Guarantee a search for explicit live-data requests if a small model misses tool selection."""

    latest = req.messages[-1].content.strip()
    if req.toolChoice != "auto":
        return ""
    normalized = re.sub(r"\s+", " ", latest.lower())
    explicit_search = re.search(r"\b(найди|поищи|посмотри|проверь)\b.{0,80}\b(интернет|сеть|онлайн|сайт)", normalized)
    live_weather = re.search(r"\b(погода|температура|прогноз)\b", normalized) and re.search(
        r"\b(сейчас|сегодня|завтра|текущ|какая|какой|москв|город|на улице)\w*\b", normalized
    )
    return latest[:500] if explicit_search or live_weather else ""


def _required_search_arguments(req: PhoneChatRequest, provider_context: str = "") -> dict[str, Any]:
    return chat_tool_policy.required_search_arguments(req.messages, req.images, provider_context)


def _forced_search_model_arguments(req: PhoneChatRequest, arguments: dict[str, Any]) -> dict[str, Any]:
    return chat_tool_policy.forced_search_model_arguments(req.messages, req.images, arguments)


def _explicit_image_aspect_ratio(req: PhoneChatRequest) -> str | None:
    return chat_tool_policy.explicit_image_aspect_ratio(req.messages)


def _requested_image_aspect_ratio(req: PhoneChatRequest) -> str:
    return chat_tool_policy.requested_image_aspect_ratio(req.messages)


def _forced_image_model_arguments(req: PhoneChatRequest, arguments: dict[str, Any]) -> dict[str, Any]:
    return chat_tool_policy.forced_image_model_arguments(req.messages, req.images, arguments)


def _required_image_arguments(req: PhoneChatRequest, provider_context: str = "") -> dict[str, Any]:
    return chat_tool_policy.required_image_arguments(req.messages, req.images, provider_context)


def _round_tools(req: PhoneChatRequest, used_tools: set[str]) -> list[dict[str, Any]]:
    return chat_tool_policy.round_tools(req.toolChoice, used_tools, PHONE_CHAT_TOOLS)


def _tool_allowed(req: PhoneChatRequest, name: str) -> bool:
    return chat_tool_policy.tool_allowed(req.toolChoice, name)


def _assistant_message(payload: dict[str, Any]) -> dict[str, Any]:
    choices = payload.get("choices") if isinstance(payload, dict) else None
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message")
        if isinstance(message, dict):
            return message
    message = payload.get("message") if isinstance(payload, dict) else None
    return message if isinstance(message, dict) else {}


def _tool_calls(payload: dict[str, Any]) -> list[dict[str, Any]]:
    calls = _assistant_message(payload).get("tool_calls")
    return [call for call in calls if isinstance(call, dict)] if isinstance(calls, list) else []


def _tool_call(call: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    function = call.get("function") if isinstance(call.get("function"), dict) else {}
    name = str(function.get("name") or "").strip()
    raw = function.get("arguments")
    if isinstance(raw, str):
        try:
            arguments = json.loads(raw)
        except json.JSONDecodeError:
            arguments = {}
    else:
        arguments = raw if isinstance(raw, dict) else {}
    return name, arguments, str(call.get("id") or f"call_{uuid.uuid4().hex[:12]}")


def _web_sources(payload: dict[str, Any]) -> list[dict[str, str]]:
    annotations = _assistant_message(payload).get("annotations")
    sources: list[dict[str, str]] = []
    seen: set[str] = set()
    for annotation in annotations if isinstance(annotations, list) else []:
        citation = annotation.get("url_citation") if isinstance(annotation, dict) and isinstance(annotation.get("url_citation"), dict) else {}
        url = str(citation.get("url") or "").strip()
        if not url.startswith(("https://", "http://")) or url in seen:
            continue
        seen.add(url)
        sources.append({"url": url[:2000], "title": str(citation.get("title") or url)[:240]})
    return sources[:8]


async def _web_search(query: str, deps: PhoneChatDependencies, config: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    value = re.sub(r"\s+", " ", query).strip()[:500]
    if len(value) < 2:
        return {"ok": False, "error": "Поисковый запрос пустой."}, {}
    headers = deps.openrouter_headers()
    if not headers.get("Authorization", "").removeprefix("Bearer ").strip():
        return {"ok": False, "error": "Поиск временно недоступен."}, {}
    body = {
        "model": str(config.get("apiModel") or PROVIDER_ENDPOINTS.prompt_improve_model),
        "messages": [
            {"role": "system", "content": "Найди актуальные сведения по запросу. Ответь кратко на русском языке и опирайся только на найденные источники."},
            {"role": "user", "content": value},
        ],
        "tools": [{"type": "openrouter:web_search", "max_total_results": 5, "search_context_size": "medium"}],
        "max_tokens": 900,
        "temperature": 0.2,
    }
    status_code, payload = await request_openrouter_chat_completion(
        base_url=PROVIDER_ENDPOINTS.openrouter_base_url,
        headers=headers,
        body=body,
        timeout_seconds=max(20, min(90, int(config.get("apiTimeoutSeconds") or 60))),
    )
    if status_code >= 400 or not isinstance(payload, dict):
        deps.record_openrouter_availability(status_code)
        return {"ok": False, "error": "Поиск временно недоступен."}, payload if isinstance(payload, dict) else {}
    deps.record_openrouter_availability(200)
    summary = _openrouter_text_content(payload).strip()
    sources = _web_sources(payload)
    return {"ok": True, "query": value, "summary": summary[:6000], "sources": sources}, payload


async def _execute_tool(name: str, arguments: dict[str, Any], deps: PhoneChatDependencies, config: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    if name == "web_search":
        return await _web_search(str(arguments.get("query") or ""), deps, config)
    if name == "generate_image":
        prompt = re.sub(r"\s+", " ", str(arguments.get("prompt") or "")).strip()[:3000]
        aspect_ratio = str(arguments.get("aspect_ratio") or "1:1")
        if aspect_ratio not in {"1:1", "9:16", "16:9", "3:2"}:
            aspect_ratio = "1:1"
        if not prompt:
            return {"ok": False, "error": "Описание изображения пустое."}, {}
        return {"ok": True, "status": "requested", "prompt": prompt, "aspectRatio": aspect_ratio}, {}
    return {"ok": False, "error": "Неизвестный инструмент."}, {}


async def _append_synthetic_tool_call(
    *,
    name: str,
    arguments_value: dict[str, Any],
    messages: list[dict[str, Any]],
    deps: PhoneChatDependencies,
    config: dict[str, Any],
    openrouter_style: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    async def execute_tool(tool_name: str, arguments: dict[str, Any]):
        return await _execute_tool(tool_name, arguments, deps, config)

    return await chat_tool_policy.append_synthetic_tool_call(
        name=name,
        arguments=arguments_value,
        messages=messages,
        execute_tool=execute_tool,
        openrouter_style=openrouter_style,
    )


async def _prime_required_tool(
    req: PhoneChatRequest,
    messages: list[dict[str, Any]],
    deps: PhoneChatDependencies,
    config: dict[str, Any],
    *,
    openrouter_style: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[str]]:
    async def execute_tool(name: str, arguments: dict[str, Any]):
        return await _execute_tool(name, arguments, deps, config)

    return await chat_tool_policy.prime_required_tool(
        tool_choice=req.toolChoice,
        messages=messages,
        required_web_query=_required_web_query(req),
        execute_tool=execute_tool,
        openrouter_style=openrouter_style,
    )


def _openrouter_text_content(payload: dict[str, Any]) -> str:
    choices = payload.get("choices") if isinstance(payload, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise RuntimeError("OpenRouter не вернул текст улучшенного промпта.")
    message = choices[0].get("message") if isinstance(choices[0].get("message"), dict) else {}
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, dict):
        return json.dumps(content, ensure_ascii=False)
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                value = part.get("text") or part.get("content") or part.get("value")
                if isinstance(value, str):
                    parts.append(value)
                elif isinstance(value, dict):
                    parts.append(json.dumps(value, ensure_ascii=False))
        if parts:
            return "".join(parts).strip()
    parsed = message.get("parsed")
    if isinstance(parsed, dict):
        return json.dumps(parsed, ensure_ascii=False)
    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list):
        for call in tool_calls:
            function = call.get("function") if isinstance(call, dict) and isinstance(call.get("function"), dict) else {}
            arguments = function.get("arguments")
            if isinstance(arguments, str) and arguments.strip():
                return arguments.strip()
            if isinstance(arguments, dict):
                return json.dumps(arguments, ensure_ascii=False)
    choice_text = choices[0].get("text")
    if isinstance(choice_text, str) and choice_text.strip():
        return choice_text.strip()
    raise RuntimeError("OpenRouter вернул неподдерживаемый формат текста.")


def _public_tool_reply(reply: str, used_tools: set[str]) -> str:
    """Keep internal tool envelopes out of the user-facing chat transcript."""
    value = reply.strip()
    if "generate_image" not in used_tools:
        return value
    parsed: Any = None
    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        pass
    if isinstance(parsed, dict) and (
        parsed.get("action") == "generate_image"
        or "action_input" in parsed
        or {"prompt", "aspect_ratio"}.intersection(parsed)
    ):
        return "Создаю изображение."
    if re.match(r"^\s*\{[\s\S]*(?:action|action_input|generate_image)[\s\S]*\}\s*$", value, re.I):
        return "Создаю изображение."
    return value


async def phone_chat_ollama(
    req: PhoneChatRequest,
    deps: PhoneChatDependencies,
    config: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any], str]:
    config = config or _chat_config(deps)
    images = _phone_chat_image_payloads(req.images)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _system_prompt(config)},
        *_phone_chat_history(req),
    ]
    if images:
        messages[-1] = {**messages[-1], "images": [encoded for _kind, encoded in images]}
    model = str(config.get("localModel") or "gemma4:31b-cloud")
    keep_alive = os.getenv("OLLAMA_KEEP_ALIVE", "-1").strip() or "-1"
    timeout = max(10, min(180, int(config.get("localTimeoutSeconds") or 45)))
    tool_runs, tool_payloads, used_tools = await _prime_required_tool(
        req, messages, deps, config, openrouter_style=False,
    )
    payload: dict[str, Any] = {}
    for _round in range(3):
        round_tools = _round_tools(req, used_tools)
        body = {
            "model": model,
            "stream": False,
            "think": False,
            "keep_alive": int(keep_alive) if keep_alive.lstrip("+-").isdigit() else keep_alive,
            "messages": messages,
            "options": {
                "temperature": 0.35,
                "num_predict": 1000,
                "num_ctx": max(4096, min(32768, int(config.get("localNumCtx") or 16384))),
            },
        }
        if round_tools:
            body["tools"] = round_tools
        content, raw_payload = await request_ollama_chat_message(body=body, timeout_seconds=timeout)
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        calls = _tool_calls(payload)
        if not calls:
            if req.toolChoice != "auto" and req.toolChoice not in used_tools:
                arguments_value = (
                    _required_image_arguments(req, content)
                    if req.toolChoice == "generate_image"
                    else _required_search_arguments(req, content)
                )
                tool_run, provider_payload = await _append_synthetic_tool_call(
                    name=req.toolChoice,
                    arguments_value=arguments_value,
                    messages=messages,
                    deps=deps,
                    config=config,
                    openrouter_style=False,
                )
                tool_runs.append(tool_run)
                if provider_payload:
                    tool_payloads.append(provider_payload)
                used_tools.add(req.toolChoice)
                continue
            reply = _public_tool_reply(content, used_tools)
            if not reply:
                raise RuntimeError("Чат не вернул ответ.")
            payload["_izo_tool_runs"] = tool_runs
            payload["_izo_tool_payloads"] = tool_payloads
            return reply[:8000], payload, model
        messages.append({**_assistant_message(payload), "role": "assistant"})
        for call in calls[:2]:
            name, arguments, _call_id = _tool_call(call)
            if not _tool_allowed(req, name):
                result = {"ok": False, "error": "Этот инструмент не выбран для текущего запроса."}
                messages.append({"role": "tool", "tool_name": name, "content": json.dumps(result, ensure_ascii=False)})
                continue
            if name == "generate_image" and req.toolChoice == "generate_image":
                arguments = _forced_image_model_arguments(req, arguments)
            if name == "web_search" and req.toolChoice == "web_search":
                arguments = _forced_search_model_arguments(req, arguments)
            if name in used_tools:
                result, provider_payload = {"ok": False, "error": "Этот инструмент уже использован в текущем ответе."}, {}
            else:
                result, provider_payload = await _execute_tool(name, arguments, deps, config)
                used_tools.add(name)
            tool_runs.append({"name": name, **result})
            if provider_payload:
                tool_payloads.append(provider_payload)
            messages.append({"role": "tool", "tool_name": name, "content": json.dumps(result, ensure_ascii=False)})
    raise RuntimeError("Чат превысил допустимое число вызовов инструментов.")


async def phone_chat_openrouter(
    req: PhoneChatRequest,
    deps: PhoneChatDependencies,
    config: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any], str]:
    headers = deps.openrouter_headers()
    if not headers.get("Authorization", "").removeprefix("Bearer ").strip():
        raise RuntimeError("Облачный маршрут чата не настроен.")
    config = config or _chat_config(deps)
    images = _phone_chat_image_payloads(req.images)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _system_prompt(config)},
        *_phone_chat_history(req),
    ]
    if images:
        messages[-1] = {
            "role": messages[-1]["role"],
            "content": [
                {"type": "text", "text": messages[-1]["content"]},
                *[
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/{kind};base64,{encoded}"},
                    }
                    for kind, encoded in images
                ],
            ],
        }
    model = str(config.get("apiModel") or PROVIDER_ENDPOINTS.prompt_improve_model)
    timeout = max(10, min(90, int(config.get("apiTimeoutSeconds") or 30)))
    tool_runs, tool_payloads, used_tools = await _prime_required_tool(
        req, messages, deps, config, openrouter_style=True,
    )
    payload: dict[str, Any] = {}
    for _round in range(3):
        body = {"model": model, "messages": messages, "temperature": 0.35, "max_tokens": 1000}
        round_tools = _round_tools(req, used_tools)
        if round_tools:
            body["tools"] = round_tools
        status_code, raw_payload = await request_openrouter_chat_completion(
            base_url=PROVIDER_ENDPOINTS.openrouter_base_url,
            headers=headers,
            body=body,
            timeout_seconds=timeout,
        )
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        if status_code >= 400:
            deps.record_openrouter_availability(status_code)
            raise RuntimeError(
                format_openrouter_public_error(
                    status_code,
                    payload,
                    truncate=lambda value, limit: value[:limit],
                )
            )
        deps.record_openrouter_availability(200)
        calls = _tool_calls(payload)
        if not calls:
            try:
                content = _openrouter_text_content(payload)
            except RuntimeError:
                content = ""
            if req.toolChoice != "auto" and req.toolChoice not in used_tools:
                arguments_value = (
                    _required_image_arguments(req, content)
                    if req.toolChoice == "generate_image"
                    else _required_search_arguments(req, content)
                )
                tool_run, provider_payload = await _append_synthetic_tool_call(
                    name=req.toolChoice,
                    arguments_value=arguments_value,
                    messages=messages,
                    deps=deps,
                    config=config,
                    openrouter_style=True,
                )
                tool_runs.append(tool_run)
                if provider_payload:
                    tool_payloads.append(provider_payload)
                used_tools.add(req.toolChoice)
                if payload:
                    tool_payloads.append(payload)
                continue
            reply = _public_tool_reply(content, used_tools)
            if not reply:
                raise RuntimeError("Чат не вернул ответ.")
            payload["_izo_tool_runs"] = tool_runs
            payload["_izo_tool_payloads"] = tool_payloads
            return reply[:8000], payload, model
        messages.append({**_assistant_message(payload), "role": "assistant"})
        for call in calls[:2]:
            name, arguments, call_id = _tool_call(call)
            if not _tool_allowed(req, name):
                result = {"ok": False, "error": "Этот инструмент не выбран для текущего запроса."}
                messages.append({"role": "tool", "tool_call_id": call_id, "content": json.dumps(result, ensure_ascii=False)})
                continue
            if name == "generate_image" and req.toolChoice == "generate_image":
                arguments = _forced_image_model_arguments(req, arguments)
            if name == "web_search" and req.toolChoice == "web_search":
                arguments = _forced_search_model_arguments(req, arguments)
            if name in used_tools:
                result, provider_payload = {"ok": False, "error": "Этот инструмент уже использован в текущем ответе."}, {}
            else:
                result, provider_payload = await _execute_tool(name, arguments, deps, config)
                used_tools.add(name)
            tool_runs.append({"name": name, **result})
            if provider_payload:
                tool_payloads.append(provider_payload)
            messages.append({"role": "tool", "tool_call_id": call_id, "content": json.dumps(result, ensure_ascii=False)})
        if payload:
            tool_payloads.append(payload)
    raise RuntimeError("Чат превысил допустимое число вызовов инструментов.")


async def phone_chat_llama_cpp(
    req: PhoneChatRequest,
    deps: PhoneChatDependencies,
    config: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any], str]:
    config = config or _chat_config(deps)
    if not _llama_cpp_chat_enabled(config):
        raise ValueError("Локальный маршрут llama.cpp сейчас отключён.")
    if req.toolChoice != "auto":
        raise ValueError("Локальный маршрут llama.cpp не поддерживает принудительный инструмент.")
    model = str(config.get("llamaCppModel") or "").strip()
    if not model:
        raise ValueError("Локальная модель llama.cpp не выбрана.")
    images = _phone_chat_image_payloads(req.images)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _system_prompt(config)},
        *_phone_chat_history(req),
    ]
    if images:
        messages[-1] = {
            "role": messages[-1]["role"],
            "content": [
                {"type": "text", "text": messages[-1]["content"]},
                *[
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/{kind};base64,{encoded}"},
                    }
                    for kind, encoded in images
                ],
            ],
        }
    timeout = max(10, min(180, int(config.get("localTimeoutSeconds") or 45)))
    body = {
        "model": model,
        "messages": messages,
        "temperature": 0.35,
        "max_tokens": 1000,
    }
    pieces: list[str] = []
    async for piece in stream_llama_cpp_chat_message(body=body, timeout_seconds=timeout):
        pieces.append(piece)
    reply = "".join(pieces).strip()
    if not reply:
        raise RuntimeError("Локальный чат не вернул ответ.")
    return reply[:8000], {"choices": [{"message": {"role": "assistant", "content": reply}}]}, model


async def route_phone_chat(
    req: PhoneChatRequest,
    deps: PhoneChatDependencies,
) -> tuple[str, dict[str, Any], str, str, str, int, str]:
    config = _chat_config(deps)
    public_model_id, provider, technical_model, token_cost, token_kind = _resolve_phone_chat_model(req, config)
    selected_config = {
        **config,
        "localModel": technical_model if provider == "local" else config.get("localModel"),
        "apiModel": technical_model if provider == "api" else config.get("apiModel"),
        "llamaCppModel": technical_model if provider == LLAMA_CHAT_PROVIDER else config.get("llamaCppModel"),
    }
    async with _phone_chat_semaphore:
        if provider == "local":
            reply, payload, model = await phone_chat_ollama(req, deps, selected_config)
        elif provider == LLAMA_CHAT_PROVIDER:
            reply, payload, model = await phone_chat_llama_cpp(req, deps, selected_config)
        else:
            reply, payload, model = await phone_chat_openrouter(req, deps, selected_config)
    return reply, payload, provider, model, public_model_id, token_cost, token_kind


OPENROUTER_PICKER_WAIT_SECONDS = 2.0
_OPENROUTER_PICKER_PROBE_SECONDS = 32.0
_OPENROUTER_PICKER_FRESH_SECONDS = 15.0


async def _openrouter_picker_ready(request: Request, deps: PhoneChatDependencies) -> tuple[bool, bool]:
    """Share one bounded app-owned balance read and never publish an old key's result."""
    if deps.openrouter_picker_key_status is None:
        return False, False

    async def current_tag() -> bytes:
        try:
            return await asyncio.to_thread(deps.openrouter_picker_key_tag) if deps.openrouter_picker_key_tag else b"fixture"
        except Exception:
            return b""

    async def _read_openrouter_picker_key() -> tuple[Any, float]:
        try:
            status = await asyncio.wait_for(deps.openrouter_picker_key_status(), _OPENROUTER_PICKER_PROBE_SECONDS)
        except Exception:
            status = {}
        return status, time.monotonic()

    tag = await current_tag()
    if not tag:
        return False, False
    state = request.app.state
    flight = getattr(state, "izo_openrouter_picker_flight", None)
    if flight is not None and flight[0] == tag and flight[1].done():
        if flight[1].cancelled() or time.monotonic() - flight[1].result()[1] >= _OPENROUTER_PICKER_FRESH_SECONDS:
            flight = None
    if flight is None or flight[0] != tag:
        if flight is not None and flight[0] != tag and not flight[1].done():
            flight[1].cancel()
        task = asyncio.create_task(_read_openrouter_picker_key())
        state.izo_openrouter_picker_flight = (tag, task)
    else:
        task = flight[1]
    try:
        status, _completed_at = await asyncio.wait_for(asyncio.shield(task), OPENROUTER_PICKER_WAIT_SECONDS)
    except TimeoutError:
        return False, True
    except asyncio.CancelledError:
        if task.cancelled():
            return False, True
        raise
    if await current_tag() != tag:
        return False, True
    key_data = status.get("data") if isinstance(status, dict) else None
    credits = status.get("credits") if isinstance(status, dict) else None
    limit = key_data.get("limit_remaining") if isinstance(key_data, dict) else None
    left = openrouter_availability.strict_nonnegative_price(limit)
    funds = openrouter_availability.strict_nonnegative_price(credits.get("calculated_balance")) if isinstance(credits, dict) and credits.get("ok") is True else None
    ready = (isinstance(status, dict) and status.get("ok") is True and status.get("configured") is True
             and (limit is None or (left is not None and left > 0)) and funds is not None and funds > 0)
    return ready, False


async def _healthy_polza_key(request: Request, deps: PhoneChatDependencies) -> tuple[str, bool]:
    health = for_application(request.app.state)

    async def current_key() -> str:
        return await asyncio.to_thread(polza_text_route.ready_key, deps.polza_api_key, deps.polza_transport)

    async def refresh() -> tuple[str, bool]:
        sample = await health.refresh(current_key, deps.polza_health_probe)
        if sample.status != "OK":
            return "", sample.status == "KEY_CHANGED"
        key = await current_key()
        if health.allows_new(key):
            return key, False
        return "", bool(key)  # Account changed or a confirmed sample expired during the read.

    try:
        # The app cache owns the probe; listing and free chat must not wait on it.
        return await asyncio.wait_for(refresh(), 2.0)
    except asyncio.TimeoutError:
        return "", True

async def _polza_phone_chat_turn(
    *,
    request: Request,
    deps: PhoneChatDependencies,
    user_id: str,
    req: PhoneChatRequest,
    config: dict[str, Any],
    plan: str,
    fingerprint: str,
    lifecycle: chat_request_lifecycle.ChatRequestLifecycle,
) -> dict[str, Any]:
    from ...integrations.polza import PolzaTransportError
    public_model_id = str(req.modelId or "").strip()
    if req.images:
        raise HTTPException(400, "Платный текстовый маршрут не принимает изображения.")
    if req.toolChoice != "auto":
        raise HTTPException(400, "Платный текстовый маршрут не поддерживает принудительный инструмент.")
    if deps.connect_db is None or deps.polza_api_key is None or config.get("enabled") is False:
        raise HTTPException(503, "Платный текстовый сервис временно недоступен.")
    with deps.connect_db() as conn:
        entitlement = polza_text_route.polza_entitlement(conn, public_model_id, plan)
    if entitlement is None:
        raise HTTPException(400, "Эта модель чата сейчас недоступна.")
    api_key, _ = await _healthy_polza_key(request, deps)
    if not api_key:
        raise HTTPException(503, "Платный текстовый сервис временно недоступен.")
    quote = entitlement["quote"]
    system_prompt = _system_prompt(config)
    messages = [{"role": "system", "content": system_prompt}, *_phone_chat_history(req)]
    try:
        messages = polza_text_route.fit_polza_history(messages, quote.max_input_tokens)
    except ValueError:
        raise HTTPException(400, "Сообщение слишком длинное для этой модели.")
    claim = lifecycle.begin(
        user_id=user_id,
        token_cost=0.0,
        request_id=req.requestId,
        fingerprint=fingerprint,
        provider="polza",
        model=public_model_id,
        exact_cost_millitokens=quote.reserve_milli_credits,
    )
    state = str(claim.get("state") or "")
    if state == "succeeded":
        response = claim.get("response")
        if isinstance(response, dict):
            return response
        raise HTTPException(503, "Не удалось восстановить сохранённый ответ чата.")
    if state in {"conflict", "processing", "failed"}:
        headers = {"Retry-After": str(max(1, int(claim.get("retry_after") or 1)))} if state == "processing" else None
        raise HTTPException(int(claim.get("status") or 503), str(claim.get("detail") or "Чат временно недоступен."), headers=headers)
    if state != "started" or not isinstance(claim.get("charge"), dict):
        raise HTTPException(503, "Не удалось безопасно начать запрос чата.")
    try:
        transport = deps.polza_transport() if deps.polza_transport is not None else None
        async with _phone_chat_semaphore:
            reply, payload = await asyncio.wait_for(
                polza_text_route.run_polza_text(
                    connect=deps.connect_db,
                    user_id=user_id,
                    request_id=req.requestId,
                    fingerprint=fingerprint,
                    public_model_id=public_model_id,
                    messages=messages,
                    api_key=api_key,
                    quote=quote,
                    transport=transport,
                ),
                timeout=60,
            )
    except asyncio.TimeoutError:
        lifecycle.fail(user_id=user_id, request_id=req.requestId, fingerprint=fingerprint,
                       status=504, detail="Чат отвечает слишком долго. Повторите запрос.", error_code="timeout")
        raise HTTPException(504, "Чат отвечает слишком долго. Повторите запрос.")
    except (PolzaTransportError, RuntimeError, ValueError):
        lifecycle.fail(user_id=user_id, request_id=req.requestId, fingerprint=fingerprint,
                       status=502, detail="Платный текстовый сервис временно недоступен.", error_code="polza_provider_error")
        raise HTTPException(502, "Платный текстовый сервис временно недоступен.")
    raw_usage = payload.get("usage")
    usage = {
        key: raw_usage[key] for key in ("prompt_tokens", "completion_tokens")
        if isinstance(raw_usage, dict) and type(raw_usage.get(key)) is int
    }
    try:
        completion = lifecycle.complete(
            user_id=user_id,
            request_id=req.requestId,
            fingerprint=fingerprint,
            reply=reply,
            provider="polza",
            public_model_id=public_model_id,
            usage=usage,
            cost_usd=None,
            token_cost=0.0,
            token_kind="main",
            reservation_quote=None,
            tool_runs=[],
            thread_id=req.threadId,
            user_content=req.messages[-1].content,
            polza_quote=quote,
        )
    except Exception:
        lifecycle.fail(user_id=user_id, request_id=req.requestId, fingerprint=fingerprint,
                       status=502, detail="Чат временно недоступен. Повторите позже.", error_code="polza_completion_error")
        raise HTTPException(502, "Чат временно недоступен. Повторите позже.")
    if str(completion.get("state") or "") != "succeeded" or not isinstance(completion.get("response"), dict):
        raise HTTPException(503, "Чат временно недоступен.")
    return completion["response"]


def create_phone_chat_router(deps: PhoneChatDependencies) -> APIRouter:
    router = APIRouter()

    def replay_or_raise(outcome: dict[str, Any]) -> dict[str, Any] | None:
        state = str(outcome.get("state") or "")
        if state == "succeeded":
            response = outcome.get("response")
            if isinstance(response, dict):
                return response
            raise HTTPException(503, "Не удалось восстановить сохранённый ответ чата.")
        if state in {"conflict", "processing", "failed"}:
            headers = None
            if state == "processing":
                headers = {"Retry-After": str(max(1, int(outcome.get("retry_after") or 1)))}
            raise HTTPException(
                int(outcome.get("status") or 503),
                str(outcome.get("detail") or "Чат временно недоступен."),
                headers=headers,
            )
        return None

    def trusted_user_id(request: Request) -> tuple[dict[str, Any], str]:
        trusted = deps.require_trusted_user(request)
        user_id = str(trusted.get("legacy_user_id") or "")
        if not user_id:
            raise HTTPException(401, "Требуется вход в аккаунт.")
        return trusted, user_id

    def trusted_user_plan(user_id: str) -> str:
        if deps.connect_db is None:
            return "mini"
        with deps.connect_db() as conn:
            row = conn.execute("SELECT plan,role FROM users WHERE id = ?", (user_id,)).fetchone()
        if row and str(row["role"] or "").lower() == "admin":
            return "admin"
        return str(row["plan"] or "mini").strip().lower() if row else "mini"

    @router.get("/api/phone/chat/threads")
    async def phone_chat_threads(request: Request) -> dict[str, Any]:
        _trusted, user_id = trusted_user_id(request)
        if deps.connect_db is None:
            return {"ok": True, "threads": []}
        with deps.connect_db() as conn:
            return {"ok": True, "threads": phone_chat_history.list_threads(conn, user_id)}

    @router.post("/api/phone/chat/threads")
    async def phone_chat_thread_create(req: PhoneChatThreadCreate, request: Request) -> dict[str, Any]:
        _trusted, user_id = trusted_user_id(request)
        if deps.connect_db is None:
            raise HTTPException(503, "История чатов временно недоступна.")
        with deps.connect_db() as conn:
            thread = phone_chat_history.create_thread(
                conn, user_id, title=req.title, chat_model_id=req.chatModelId,
                image_model_id=req.imageModelId, video_model_id=req.videoModelId,
                context_chars=req.contextChars,
            )
            conn.commit()
        return {"ok": True, "thread": thread}

    @router.patch("/api/phone/chat/threads/{thread_id}")
    async def phone_chat_thread_update(thread_id: str, req: PhoneChatThreadUpdate, request: Request) -> dict[str, Any]:
        _trusted, user_id = trusted_user_id(request)
        if deps.connect_db is None:
            raise HTTPException(503, "История чатов временно недоступна.")
        with deps.connect_db() as conn:
            thread = phone_chat_history.update_thread(conn, user_id, thread_id, req.model_dump(exclude_none=True))
            conn.commit()
        if thread is None:
            raise HTTPException(404, "Чат не найден.")
        return {"ok": True, "thread": thread}

    @router.delete("/api/phone/chat/threads/{thread_id}")
    async def phone_chat_thread_delete(thread_id: str, request: Request) -> dict[str, Any]:
        _trusted, user_id = trusted_user_id(request)
        if deps.connect_db is None:
            raise HTTPException(503, "История чатов временно недоступна.")
        with deps.connect_db() as conn:
            deleted = phone_chat_history.delete_thread(conn, user_id, thread_id)
            conn.commit()
        if not deleted:
            raise HTTPException(404, "Чат не найден.")
        return {"ok": True}

    @router.get("/api/phone/chat/threads/{thread_id}/messages")
    async def phone_chat_thread_messages(thread_id: str, request: Request) -> dict[str, Any]:
        _trusted, user_id = trusted_user_id(request)
        if deps.connect_db is None:
            return {"ok": True, "messages": []}
        with deps.connect_db() as conn:
            thread = phone_chat_history.get_thread(conn, user_id, thread_id)
            messages = phone_chat_history.list_messages(conn, user_id, thread_id) if thread else []
        if thread is None:
            raise HTTPException(404, "Чат не найден.")
        return {"ok": True, "thread": thread, "messages": messages}

    @router.patch("/api/phone/chat/threads/{thread_id}/messages/{message_id}/tools")
    async def phone_chat_message_tools(thread_id: str, message_id: str, req: PhoneChatToolsUpdate, request: Request) -> dict[str, Any]:
        _trusted, user_id = trusted_user_id(request)
        if deps.connect_db is None:
            raise HTTPException(503, "История чатов временно недоступна.")
        with deps.connect_db() as conn:
            updated = phone_chat_history.update_message_tools(conn, user_id, thread_id, message_id, req.tools)
            conn.commit()
        if not updated:
            raise HTTPException(404, "Сообщение не найдено.")
        return {"ok": True}

    @router.get("/api/phone/chat/models")
    async def phone_chat_models(request: Request) -> dict[str, Any]:
        _trusted, user_id = trusted_user_id(request)
        plan = trusted_user_plan(user_id)
        config = _chat_config(deps)
        models: list[dict[str, Any]] = []
        if _llama_cpp_chat_enabled(config):
            llama_status = await fetch_llama_cpp_models_status()
            if llama_status.get("ok"):
                for row in llama_status.get("models", []):
                    if not isinstance(row, dict):
                        continue
                    model_id = str(row.get("id") or "").strip()
                    if not model_id:
                        continue
                    models.append({
                        "id": f"{LLAMA_CHAT_PREFIX}{model_id}",
                        "name": model_id,
                        "provider": "local",
                        "tokenCost": 0,
                        "tokenKind": "free",
                        "description": "Локальная модель llama.cpp на вашем сервере · сообщения бесплатны",
                        "available": True,
                        "unavailableReason": "",
                        "contextChars": int(config.get("contextChars") or 60000),
                    })
        # «ИЗО Чат» — имя чата, а не строка каталога: пока локальный рантайм
        # даёт настоящие строки моделей, обобщённая строка-алиас дублировала
        # бы тот же чат для пользователя. Она остаётся единственным локальным
        # вариантом, когда настоящих локальных строк нет.
        local_listed = any(
            chat_model_defaults.is_local_public_model(str(item["id"])) for item in models
        )
        if config.get("enabled") is not False and config.get("localEnabled") is not False and not local_listed:
            models.append({
                "id": chat_model_defaults.LOCAL_CHAT_ALIAS,
                "name": str(config.get("localLabel") or "ИЗО Чат"),
                "provider": "local",
                "tokenCost": 0,
                "tokenKind": "free",
                "description": "Базовая локальная модель · сообщения бесплатны",
                "contextChars": int(config.get("contextChars") or 60000),
                "runtimeContextTokens": int(config.get("localNumCtx") or 16384),
            })
        published_api = {
            str(value) for value in config.get("publishedApiModels", config.get("enabledApiModels", []))
            if str(value).strip()
        }
        enabled_api = {
            str(value) for value in config.get("enabledApiModels", [])
            if str(value) in published_api
        }
        tier_access = config.get("apiTierAccess") if isinstance(config.get("apiTierAccess"), dict) else {}
        allowed_api = set(enabled_api) if plan == "admin" else {str(value) for value in tier_access.get(plan, []) if str(value).strip()}
        costs = config.get("apiTokenCosts") if isinstance(config.get("apiTokenCosts"), dict) else {}
        exchange = deps.usd_rub_snapshot() if deps.usd_rub_snapshot is not None else {}
        economy = deps.openrouter_economy() if deps.openrouter_economy is not None else {}
        usd_rub = float(exchange.get("rate") or 0)
        token_rub = max(0.01, float(economy.get("tokenRub") or 5))

        customer_plans = ("free", "mini", "plus", "pro", "business")
        plans_by_model = {
            model_id: [tier for tier in customer_plans if model_id in tier_access.get(tier, [])]
            for model_id in enabled_api
        }
        eligible = {model_id for model_id in enabled_api
                    if (model_id in allowed_api or plans_by_model[model_id])
                    and not polza_text_route.polza_is_provider(model_id)} if config.get("enabled") is not False else set()
        priced = await openrouter_availability.usable_text_prices(
            deps.openrouter_text_models, deps.connect_db,
            fetch_key_status=deps.openrouter_key_status, fetch_fresh_catalog=deps.openrouter_recovery_catalog,
        ) if eligible else {}
        locked_openrouter_ready, models_pending = (False, False)
        if priced.keys() & (eligible - allowed_api):
            locked_openrouter_ready, models_pending = await _openrouter_picker_ready(request, deps)
        for model_id in dict.fromkeys(str(value) for value in config.get("enabledApiModels", [])):
            if (model_id not in eligible or model_id not in priced
                    or (model_id not in allowed_api and not locked_openrouter_ready)):
                continue
            if config.get("usageBillingEnabled", True) and (usd_rub <= 0 or not math.isfinite(usd_rub)):
                continue
            item, input_price, output_price = priced[model_id]
            pricing = chat_billing.build_text_model_economics(
                input_per_million_usd=input_price,
                output_per_million_usd=output_price,
                exchange_rate=usd_rub if usd_rub > 0 else None,
                funding_reserve_percent=float(economy.get("usdFeePercent") or 0),
                minimum_margin_percent=float(economy.get("minMarginPercent") or 0),
                token_rub=token_rub,
                observed_at=str(exchange.get("fetchedAt") or exchange.get("sourceDate") or "") or None,
            )
            input_quote = pricing.get("inputPerMillion") or {}
            output_quote = pricing.get("outputPerMillion") or {}
            input_per_million = float(input_quote.get("reservedTokens") or 0)
            output_per_million = float(output_quote.get("reservedTokens") or 0)
            models.append({
                "id": model_id,
                "name": str(item.get("name") or model_id.rsplit("/", 1)[-1]),
                "provider": "api",
                "tokenCost": float(costs.get(model_id) or 0.1),
                "tokenKind": "main",
                "description": "Оплата по фактическому объёму ответа",
                "usageBased": bool(config.get("usageBillingEnabled", True)),
                "priceGuidance": "Цена зависит от истории, изображений и длины ответа; максимум резервируется заранее, остаток возвращается.",
                "available": model_id in allowed_api,
                **({"requiredPlans": plans_by_model[model_id]} if model_id not in allowed_api else {}),
                "unavailableReason": "",
                "contextLength": int(item.get("contextLength") or 0),
                "inputPerMillionUsd": input_price,
                "outputPerMillionUsd": output_price,
                "inputPerMillionProductTokens": input_per_million,
                "outputPerMillionProductTokens": output_per_million,
                "retailPerMillionProductTokens": math.ceil(max(input_per_million, output_per_million) * 100) / 100,
                "economics": pricing,
                "contextChars": min(int(config.get("contextChars") or 60000), max(4000, int(item.get("contextLength") or 15000) * 4)),
            })
        if deps.connect_db is not None and deps.polza_api_key is not None and config.get("enabled") is not False:
            with deps.connect_db() as conn:
                polza_models = polza_text_route.polza_chat_models(conn, plan, customer_plans=customer_plans)
            if polza_models:
                ready_key, pending_polza = await _healthy_polza_key(request, deps)
                models_pending = models_pending or pending_polza
                if ready_key:
                    models.extend(polza_models)
        if deps.public_tariff_settings is not None and any(item.get("requiredPlans") for item in models):
            tariff_settings = await asyncio.to_thread(deps.public_tariff_settings)
            for item in models:
                required = item.get("requiredPlans", [])
                if required:
                    item["requiredPlanLabels"] = {plan: str(tariff_settings.get(plan, {}).get("title") or "").strip()[:40] for plan in required}
        default_model = str(config.get("defaultModel") or chat_model_defaults.LOCAL_CHAT_ALIAS)
        available_ids = {str(item["id"]) for item in models if item.get("available", True)}
        if default_model not in available_ids:
            # Fallback lands only on a visible eligible local option, never
            # silently on a paid model; empty means the pickers show no default.
            default_model = next((
                str(item["id"]) for item in models
                if chat_model_defaults.is_local_public_model(str(item["id"])) and item.get("available", True)
            ), "")
        result = {"ok": True, "defaultModel": default_model, "plan": plan, "models": models}
        if models_pending:
            result["modelsPending"] = True
        return result

    @router.post("/api/phone/chat")
    async def phone_chat(req: PhoneChatRequest, request: Request) -> dict[str, Any]:
        trusted, user_id = trusted_user_id(request)
        if req.messages[-1].role != "user":
            raise HTTPException(400, "Последним в чате должно быть сообщение пользователя.")
        try:
            _phone_chat_image_payloads(req.images)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        lifecycle = deps.request_lifecycle
        if lifecycle is None:
            raise HTTPException(503, "Защита повторных запросов чата не настроена.")
        fingerprint = chat_request_lifecycle.phone_chat_request_fingerprint(
            messages=req.messages,
            route=req.route,
            tool_choice=req.toolChoice,
            model_id=req.modelId,
            images=req.images,
            thread_id=req.threadId,
        )
        replay = replay_or_raise(lifecycle.inspect(
            user_id=user_id,
            request_id=req.requestId,
            fingerprint=fingerprint,
        ))
        if replay is not None:
            return replay
        routed_req = req
        if req.threadId and deps.connect_db is not None:
            with deps.connect_db() as conn:
                thread = phone_chat_history.get_thread(conn, user_id, req.threadId)
                if thread is None:
                    raise HTTPException(404, "Чат не найден.")
                history = phone_chat_history.bounded_history(conn, user_id, req.threadId, int(thread["contextChars"]))
            messages = [PhoneChatTurn(**item) for item in [*history, req.messages[-1].model_dump()]][-100:]
            routed_req = req.model_copy(update={"messages": messages, "modelId": req.modelId or thread["chatModelId"]})
        config = _chat_config(deps)
        plan = trusted_user_plan(user_id)
        polza_id = routed_req.modelId or (config.get("defaultModel") if routed_req.route == "auto" else None)
        if polza_text_route.polza_is_provider(polza_id):
            return await _polza_phone_chat_turn(
                request=request, deps=deps, user_id=user_id, req=routed_req.model_copy(update={"modelId": polza_id}), config=config,
                plan=plan, fingerprint=fingerprint, lifecycle=lifecycle,
            )
        try:
            _public_id, selected_provider, selected_model, selected_cost, selected_kind = _resolve_phone_chat_model(routed_req, config, plan)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if selected_provider == LLAMA_CHAT_PROVIDER:
            llama_status = await fetch_llama_cpp_models_status()
            listed = {
                str(row.get("id") or "").strip()
                for row in llama_status.get("models", [])
                if isinstance(row, dict)
            }
            if not llama_status.get("ok") or selected_model not in listed:
                raise HTTPException(400, "Эта локальная модель сейчас недоступна.")
        reservation_quote: dict[str, Any] | None = None
        if selected_provider == "api":
            priced = await openrouter_availability.usable_text_prices(
                deps.openrouter_text_models, deps.connect_db,
                fetch_key_status=deps.openrouter_key_status, fetch_fresh_catalog=deps.openrouter_recovery_catalog,
                require_model=selected_model,
            )
            if selected_model not in priced:
                raise HTTPException(503, "Для этой модели пока нет проверенной цены или поставщик недоступен.")
            _item, input_price, output_price = priced[selected_model]
            if config.get("usageBillingEnabled", True):
                exchange = deps.usd_rub_snapshot() if deps.usd_rub_snapshot is not None else {}
                economy = deps.openrouter_economy() if deps.openrouter_economy is not None else {}
                rate = openrouter_availability.strict_nonnegative_price(exchange.get("rate"))
                if not rate:
                    raise HTTPException(503, "Для этой модели пока нет проверенного курса валют.")
                try:
                    reservation_quote = chat_billing.build_chat_reservation_quote(
                        messages=routed_req.messages, image_count=len(routed_req.images),
                        input_per_million_usd=input_price, output_per_million_usd=output_price,
                        exchange_rate=rate,
                        funding_reserve_percent=float(economy.get("usdFeePercent") or 0),
                        minimum_margin_percent=float(economy.get("minMarginPercent") or 0),
                        token_rub=float(economy.get("tokenRub") or 5),
                    )
                except (TypeError, ValueError) as exc:
                    raise HTTPException(503, "Для этой модели пока нет проверенной цены.") from exc
                selected_cost = float(reservation_quote["reservedTokens"])
        claim = lifecycle.begin(
            user_id=user_id,
            token_cost=selected_cost,
            request_id=req.requestId,
            fingerprint=fingerprint,
            provider=selected_provider,
            model=selected_model,
        )
        replay = replay_or_raise(claim)
        if replay is not None:
            return replay
        if claim.get("state") != "started" or not isinstance(claim.get("charge"), dict):
            raise HTTPException(503, "Не удалось безопасно начать запрос чата.")
        started = time.monotonic()
        try:
            routed = await asyncio.wait_for(
                route_phone_chat(routed_req, deps),
                timeout=185,
            )
            if len(routed) == 4:  # Compatibility for older isolated route test doubles.
                reply, provider_payload, provider, model = routed
                public_model_id, token_cost, token_kind = _public_id, selected_cost, selected_kind
            else:
                reply, provider_payload, provider, model, public_model_id, token_cost, token_kind = routed
            usage = provider_payload.get("usage") if isinstance(provider_payload.get("usage"), dict) else {}
            tool_runs = provider_payload.pop("_izo_tool_runs", []) if isinstance(provider_payload, dict) else []
            tool_payloads = provider_payload.pop("_izo_tool_payloads", []) if isinstance(provider_payload, dict) else []
            cost = float(extract_openrouter_generation_cost(provider_payload) or 0) if provider == "api" else 0.0
            cost += sum(
                float(extract_openrouter_generation_cost(item) or 0)
                for item in tool_payloads
                if isinstance(item, dict)
            )
            completion = lifecycle.complete(
                user_id=user_id,
                request_id=req.requestId,
                fingerprint=fingerprint,
                reply=reply,
                provider=provider,
                public_model_id=public_model_id,
                usage=usage,
                cost_usd=cost,
                token_cost=token_cost,
                token_kind=token_kind,
                reservation_quote=reservation_quote,
                tool_runs=tool_runs,
                thread_id=req.threadId,
                user_content=req.messages[-1].content,
            )
            response = replay_or_raise(completion)
            if response is None:
                raise RuntimeError("PHONE_CHAT_COMPLETION_OUTCOME_INVALID")
            settlement = completion.get("settlement") if isinstance(completion.get("settlement"), dict) else None
        except Exception as exc:
            if isinstance(exc, ValueError):
                status, detail, error_code = 400, str(exc), "invalid_provider_result"
            elif isinstance(exc, asyncio.TimeoutError):
                status, detail, error_code = 504, "Чат отвечает слишком долго. Повторите запрос.", "timeout"
            elif isinstance(exc, HTTPException):
                status = int(exc.status_code)
                detail = str(exc.detail)
                error_code = "http_error"
            elif isinstance(exc, (httpx.HTTPError, RuntimeError)):
                status, detail, error_code = (
                    502,
                    "Чат временно недоступен. Повторите позже или обратитесь в поддержку.",
                    "provider_or_completion_error",
                )
            else:
                status, detail, error_code = (
                    502,
                    "Чат временно недоступен. Повторите позже или обратитесь в поддержку.",
                    "unexpected_chat_error",
                )
            try:
                failure = lifecycle.fail(
                    user_id=user_id,
                    request_id=req.requestId,
                    fingerprint=fingerprint,
                    status=status,
                    detail=detail,
                    error_code=error_code,
                )
            except Exception as refund_exc:
                raise HTTPException(
                    503,
                    "Не удалось подтвердить возврат токенов. Повторите запрос позже.",
                ) from refund_exc
            if failure.get("state") == "succeeded" and isinstance(failure.get("response"), dict):
                return failure["response"]
            raise HTTPException(
                int(failure.get("status") or status),
                str(failure.get("detail") or detail),
            ) from exc
        try:
            deps.record_event(
                "phone_chat_answered",
                internal_user_id=trusted.get("internal_user_id"),
                legacy_user_id=trusted.get("legacy_user_id"),
                session_id=trusted.get("session_id"),
                platform="web",
                request=request,
                properties={
                    "model": model,
                    "provider": provider,
                    "message_count": len(req.messages),
                    "input_chars": sum(len(turn.content) for turn in req.messages),
                    "image_count": len(req.images),
                    "output_chars": len(reply),
                    "latency_ms": round((time.monotonic() - started) * 1000),
                    "cost_usd": cost,
                    "product_token_cost": response["chargedTokens"],
                    "product_token_kind": token_kind,
                    "provider_usage": usage,
                    "billing_quote": reservation_quote,
                    "billing_settlement": settlement,
                    "tools": [str(item.get("name") or "") for item in tool_runs if isinstance(item, dict)],
                },
            )
        except Exception:
            pass
        return response

    @router.post("/api/phone/chat/stream")
    async def phone_chat_stream(req: PhoneChatRequest, request: Request):
        """Incremental chat for the opt-in local llama.cpp model only.

        This is not a generic proxy: the response carries our own SSE events
        (delta/done/error), the destination stays env-fixed and the terminal
        ``done`` event is emitted only after the completed answer and its
        replay result are durably saved by the shared request lifecycle.
        """

        _trusted, user_id = trusted_user_id(request)
        if req.messages[-1].role != "user":
            raise HTTPException(400, "Последним в чате должно быть сообщение пользователя.")
        try:
            _phone_chat_image_payloads(req.images)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if req.toolChoice not in {"auto", "web_search"}:
            raise HTTPException(400, "Локальный маршрут llama.cpp не поддерживает принудительный инструмент.")
        if req.toolChoice == "web_search":
            try:
                izo_free_search.normalize_query(req.messages[-1].content)
            except ValueError as exc:
                raise HTTPException(400, "Введите непустой короткий запрос для веб-поиска.") from exc
        lifecycle = deps.request_lifecycle
        if lifecycle is None:
            raise HTTPException(503, "Защита повторных запросов чата не настроена.")
        fingerprint = chat_request_lifecycle.phone_chat_request_fingerprint(
            messages=req.messages,
            route=req.route,
            tool_choice=req.toolChoice,
            model_id=req.modelId,
            images=req.images,
            thread_id=req.threadId,
        )
        saved = replay_or_raise(lifecycle.inspect(
            user_id=user_id,
            request_id=req.requestId,
            fingerprint=fingerprint,
        ))
        if saved is not None:
            # Repeated requestId: replay the saved result, never re-run inference.
            return _stream_response(_single_event(_sse_frame("done", saved)))
        routed_req = req
        if req.threadId and deps.connect_db is not None:
            with deps.connect_db() as conn:
                thread = phone_chat_history.get_thread(conn, user_id, req.threadId)
                if thread is None:
                    raise HTTPException(404, "Чат не найден.")
                history = phone_chat_history.bounded_history(conn, user_id, req.threadId, int(thread["contextChars"]))
            messages = [PhoneChatTurn(**item) for item in [*history, req.messages[-1].model_dump()]][-100:]
            routed_req = req.model_copy(update={"messages": messages, "modelId": req.modelId or thread["chatModelId"]})
        config = _chat_config(deps)
        plan = trusted_user_plan(user_id)
        try:
            public_model_id, provider, selected_model, _selected_cost, _selected_kind = _resolve_phone_chat_model(routed_req, config, plan)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if provider != LLAMA_CHAT_PROVIDER:
            raise HTTPException(400, "Потоковый чат доступен только для локальной модели llama.cpp.")
        llama_status = await fetch_llama_cpp_models_status()
        listed = {
            str(row.get("id") or "").strip()
            for row in llama_status.get("models", [])
            if isinstance(row, dict)
        }
        if not llama_status.get("ok") or selected_model not in listed:
            raise HTTPException(400, "Эта локальная модель сейчас недоступна.")
        claim = lifecycle.begin(
            user_id=user_id,
            token_cost=0.0,
            request_id=req.requestId,
            fingerprint=fingerprint,
            provider=LLAMA_CHAT_PROVIDER,
            model=selected_model,
        )
        saved = replay_or_raise(claim)
        if saved is not None:
            return _stream_response(_single_event(_sse_frame("done", saved)))
        if str(claim.get("state") or "") != "started" or not isinstance(claim.get("charge"), dict):
            raise HTTPException(503, "Не удалось безопасно начать запрос чата.")
        images = _phone_chat_image_payloads(routed_req.images)
        messages_payload: list[dict[str, Any]] = [
            {"role": "system", "content": _system_prompt(config)},
            *_phone_chat_history(routed_req),
        ]
        if images:
            messages_payload[-1] = {
                "role": messages_payload[-1]["role"],
                "content": [
                    {"type": "text", "text": messages_payload[-1]["content"]},
                    *[
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/{kind};base64,{encoded}"},
                        }
                        for kind, encoded in images
                    ],
                ],
            }
        timeout = max(10, min(180, int(config.get("localTimeoutSeconds") or 45)))
        provider_body = {"model": selected_model, "messages": messages_payload, "temperature": 0.35, "max_tokens": 1000}

        async def events():
            saved_reply = False
            try:
                tools = []
                notice = ""
                if req.toolChoice == "web_search":
                    tool, evidence = await izo_free_search.prepare_chat_search(
                        req.messages[-1].content, chat_model_defaults.normalize_web_search(config.get("webSearch")),
                    )
                    tools.append(tool)
                    if evidence:
                        messages_payload[0]["content"] += evidence
                    else:
                        notice = {
                            "disabled": "Веб-поиск выключен.",
                            "unavailable": "Веб-поиск временно недоступен. Попробуйте позже.",
                            "empty": "Веб-поиск не нашёл результатов. Уточните запрос.",
                            "filtered": "Поиск нашёл результаты, но без подходящих ссылок. Уточните запрос.",
                        }.get(tool["status"], "Веб-поиск временно недоступен. Попробуйте позже.")
                if notice:
                    yield _sse_frame("delta", {"text": notice})
                    reply = notice
                else:
                    async with _phone_chat_semaphore:
                        pieces: list[str] = []
                        async for piece in stream_llama_cpp_chat_message(body=provider_body, timeout_seconds=timeout):
                            pieces.append(piece)
                            yield _sse_frame("delta", {"text": piece})
                        reply = "".join(pieces).strip()
                if not reply:
                    raise RuntimeError("Локальный чат не вернул ответ.")
                completion = lifecycle.complete(
                    user_id=user_id,
                    request_id=req.requestId,
                    fingerprint=fingerprint,
                    reply=reply,
                    provider=LLAMA_CHAT_PROVIDER,
                    public_model_id=public_model_id,
                    usage={},
                    cost_usd=0.0,
                    token_cost=0.0,
                    token_kind="free",
                    reservation_quote=None,
                    tool_runs=tools,
                    thread_id=req.threadId,
                    user_content=req.messages[-1].content,
                )
                if str(completion.get("state") or "") != "succeeded" or not isinstance(completion.get("response"), dict):
                    raise RuntimeError("PHONE_CHAT_COMPLETION_OUTCOME_INVALID")
                saved_reply = True
                yield _sse_frame("done", completion["response"])
            except (asyncio.CancelledError, GeneratorExit):
                # Client abort: the answer was not fully delivered, so it must
                # never become a completed record.
                if not saved_reply:
                    try:
                        lifecycle.fail(
                            user_id=user_id,
                            request_id=req.requestId,
                            fingerprint=fingerprint,
                            status=499,
                            detail="Запрос чата был прерван.",
                            error_code="client_abort",
                        )
                    except Exception:
                        pass
                raise
            except Exception as exc:
                if isinstance(exc, ValueError):
                    status, detail, error_code = 400, str(exc), "invalid_provider_result"
                elif isinstance(exc, asyncio.TimeoutError):
                    status, detail, error_code = 504, "Чат отвечает слишком долго. Повторите запрос.", "timeout"
                elif isinstance(exc, (httpx.HTTPError, RuntimeError)):
                    status, detail, error_code = (
                        502,
                        "Чат временно недоступен. Повторите позже или обратитесь в поддержку.",
                        "provider_or_completion_error",
                    )
                else:
                    status, detail, error_code = (
                        502,
                        "Чат временно недоступен. Повторите позже или обратитесь в поддержку.",
                        "unexpected_chat_error",
                    )
                if not saved_reply:
                    try:
                        lifecycle.fail(
                            user_id=user_id,
                            request_id=req.requestId,
                            fingerprint=fingerprint,
                            status=status,
                            detail=detail,
                            error_code=error_code,
                        )
                    except Exception:
                        pass
                yield _sse_frame("error", {"status": status, "detail": detail})

        return _stream_response(events())

    return router
