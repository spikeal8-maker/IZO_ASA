"""Deployment-enrolled private ComfyUI sources for the admin Config UI.

The deployment enrolls sources through the `COMFYUI_SOURCE_REGISTRY_JSON`
environment variable; administrators can only select, probe and activate an
enrolled entry. Admin input (friendly label + server address) never becomes a
raw dispatch target: it resolves to exactly one enrolled source id or fails
with an actionable Russian error. Activation persists the choice atomically
behind an idle gate (zero active jobs) in one SQLite transaction together with
the audit row, so running jobs are never retargeted. No secrets are stored.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

import httpx

from app.services.comfyui_bridge_probe import canonical_shape, probe_canonical_bridge

SETTINGS_KEY = "comfyui_source_v1"
REGISTRY_ENV = "COMFYUI_SOURCE_REGISTRY_JSON"
MAX_SOURCES = 32
PROBE_TTL_SECONDS = 120.0
PROBE_TIMEOUT_SECONDS = 4.0
# Fail-closed idle gate: every job whose status is NOT terminal counts as active,
# so unknown or future statuses block switching instead of silently retargeting.
TERMINAL_JOB_STATUSES = ("completed", "failed", "cancelled", "expired")
# The deployment runs one uvicorn process (`uvicorn main:app`, no --workers);
# activation rebinds the process-global dispatch URL inside the same SQLite
# write transaction, which is atomic for that single-process asyncio contract.
# A multi-worker topology would leave sibling processes on a stale URL, so it
# is rejected instead of silently retargeting them.
MULTIWORKER_ENV_KEYS = ("WEB_CONCURRENCY", "UVICORN_WORKERS", "GUNICORN_WORKERS", "WORKERS")
# Exact application-owned native T2I topology (mirrors the comfyui-private-v1
# guarded transport); a probe must see these classes on the source itself.
NATIVE_T2I_NODE_CLASSES = frozenset({
    "CLIPLoader", "VAELoader", "UNETLoader", "CLIPTextEncode",
    "ModelSamplingAuraFlow", "EmptyFlux2LatentImage", "KSampler", "VAEDecode", "SaveImage",
})
APPROVED_UNET = "flux-2-klein-4b-fp8.safetensors"
APPROVED_VAE = "flux2-vae.safetensors"
APPROVED_CLIP_PREFIX = "qwen_3_4b"
APPROVED_CLIP_SUFFIX = ".safetensors"
# The canonical private-bridge contract (measured 1Panel 50ceac5) lives in
# comfyui_bridge_probe; only that recognized shape may use the second GET.

_SOURCE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
_PROBE_CACHE: dict[str, tuple[float, str]] = {}


class ComfyUISourceError(Exception):
    """Actionable Russian error carrying the HTTP status for the admin API."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = int(status)
        self.detail = str(detail)


@dataclass(frozen=True)
class ComfyUISource:
    id: str
    label: str
    base_url: str

    def public(self) -> dict[str, str]:
        return {"id": self.id, "label": self.label, "baseUrl": self.base_url}


def _parse_origin(raw: Any) -> str | None:
    """Normalize a server address to a scheme://host[:port] origin.

    Accepts `host:port` or a full http(s) URL. Only literal loopback/private
    addresses and `localhost` pass; public targets, link-local/metadata
    ranges, credentials, paths, queries and fragments are rejected.
    """

    text = str(raw or "").strip()
    if not text or len(text) > 255 or any(character.isspace() for character in text):
        return None
    if "://" not in text:
        text = f"http://{text}"
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    if parts.username or parts.password or parts.query or parts.fragment:
        return None
    if parts.path not in ("", "/"):
        return None
    host = (parts.hostname or "").lower()
    if not host:
        return None
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        address = None
    if address is not None:
        if address.is_multicast or address.is_unspecified or address.is_link_local:
            return None
        if not (address.is_loopback or address.is_private):
            return None
    elif host != "localhost":
        return None
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and not 1 <= port <= 65535:
        return None
    if port is None or (parts.scheme, port) in (("http", 80), ("https", 443)):
        return f"{parts.scheme}://{netloc}"
    return f"{parts.scheme}://{netloc}:{port}"


def load_registry(env: Mapping[str, str] | None = None) -> tuple[list[ComfyUISource], str | None]:
    """Return enrolled sources plus a Russian diagnostic when the registry is unusable."""

    environment = os.environ if env is None else env
    raw = str(environment.get(REGISTRY_ENV) or "").strip()
    if not raw:
        return [], (
            "Реестр источников ComfyUI не настроен: переменная "
            f"{REGISTRY_ENV} пуста. Попросите владельца развёртывания зарегистрировать "
            "приватный источник и перезапустить сервер."
        )
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return [], f"Реестр источников ComfyUI повреждён: {REGISTRY_ENV} не является корректным JSON. Обратитесь к владельцу развёртывания."
    if not isinstance(payload, list) or not 1 <= len(payload) <= MAX_SOURCES:
        return [], f"Реестр источников ComfyUI некорректен: ожидается список от 1 до {MAX_SOURCES} источников."
    entries: list[ComfyUISource] = []
    seen_ids: set[str] = set()
    seen_pairs: set[tuple[str, str]] = set()
    for item in payload:
        if not isinstance(item, dict):
            return [], "Реестр источников ComfyUI некорректен: каждый источник должен быть объектом."
        source_id = str(item.get("id") or "").strip()
        label = str(item.get("label") or "").strip()
        base_url = _parse_origin(item.get("baseUrl"))
        if not _SOURCE_ID.fullmatch(source_id):
            return [], f"Реестр источников ComfyUI некорректен: идентификатор «{source_id[:40]}» должен быть строчным (a-z0-9-, до 64 символов)."
        if source_id in seen_ids:
            return [], f"Реестр источников ComfyUI некорректен: идентификатор «{source_id}» встречается более одного раза."
        if not label or len(label) > 120:
            return [], f"Реестр источников ComfyUI некорректен: у источника «{source_id}» пустое или слишком длинное название."
        if base_url is None:
            return [], (
                f"Реестр источников ComfyUI некорректен: адрес источника «{source_id}» "
                "должен быть приватным (127.0.0.1, 10.x, 172.16-31.x, 192.168.x, localhost) с портом."
            )
        pair = (label, base_url)
        if pair in seen_pairs:
            return [], f"Реестр источников ComfyUI некорректен: источник «{source_id}» дублирует название и адрес другого источника."
        seen_ids.add(source_id)
        seen_pairs.add(pair)
        entries.append(ComfyUISource(id=source_id, label=label, base_url=base_url))
    return entries, None


def deployment_topology_error(env: Mapping[str, str] | None = None) -> str | None:
    """Russian rejection when the deployment looks multi-process (stale-URL siblings)."""

    environment = os.environ if env is None else env
    for key in MULTIWORKER_ENV_KEYS:
        raw = str(environment.get(key) or "").strip()
        if raw.isdigit() and int(raw) > 1:
            return (
                f"Переключение источника заблокировано: развёртывание похоже на многопроцессное "
                f"({key}={raw}). Активация источника допустима только в однопровессном развёртывании; "
                "попросите владельца развёртывания подтвердить однопроцессный контур."
            )
    return None


def normalize_address(address: Any) -> str | None:
    return _parse_origin(address)


def resolve_source(entries: list[ComfyUISource], label: Any, address: Any) -> ComfyUISource:
    """Resolve canonical admin input to exactly one enrolled source, without any network call."""

    label_text = str(label or "").strip()
    origin = _parse_origin(address)
    if origin is None:
        raise ComfyUISourceError(
            400,
            f"Некорректный адрес источника «{str(address or '')[:80]}». Ожидается приватный адрес "
            "вида 10.0.0.5:8188 или http://127.0.0.1:8188.",
        )
    matches = [entry for entry in entries if entry.label == label_text and entry.base_url == origin]
    if not matches:
        known = ", ".join(f"«{entry.label}»" for entry in entries[:5]) or "— реестр пуст"
        raise ComfyUISourceError(
            400,
            f"Источник «{label_text[:80]}» ({origin}) не зарегистрирован в развёртывании. "
            f"Зарегистрированные источники: {known}. Попросите владельца добавить источник в реестр.",
        )
    if len(matches) > 1:
        raise ComfyUISourceError(409, "Несколько источников реестра совпадают с введёнными названием и адресом. Уточните выбор у владельца развёртывания.")
    return matches[0]


def _loader_choice(payload: dict[str, Any], node_name: str, field: str, predicate: Callable[[str], bool]) -> bool:
    """Exact approved-asset check inside one loader enum (single-slot or [choices, properties])."""

    node = payload.get(node_name)
    inputs = node.get("input") if isinstance(node, dict) else None
    if not isinstance(inputs, dict):
        return False
    for group in ("required", "optional"):
        spec = inputs.get(group)
        if not isinstance(spec, dict) or field not in spec:
            continue
        entry = spec[field]
        if (
            isinstance(entry, list) and len(entry) in (1, 2)
            and (len(entry) == 1 or isinstance(entry[1], dict))
            and isinstance(entry[0], list)
            and any(isinstance(name, str) and predicate(name) for name in entry[0])
        ):
            return True
    return False


def _clip_approved(name: str) -> bool:
    return name.startswith(APPROVED_CLIP_PREFIX) and name.endswith(APPROVED_CLIP_SUFFIX)


def probe_is_fresh(source_id: str, base_url: str, *, now: Callable[[], float] = time.monotonic) -> bool:
    item = _PROBE_CACHE.get(source_id)
    return bool(item and item[1] == base_url and item[0] > now())


def probe_state(source_id: str | None, *, now: Callable[[], float] = time.monotonic) -> dict[str, Any] | None:
    if not source_id:
        return None
    item = _PROBE_CACHE.get(source_id)
    if not item or item[0] <= now():
        return None
    return {"sourceId": source_id, "validUntilIn": max(0, int(item[0] - now()))}


def clear_probe_cache() -> None:
    _PROBE_CACHE.clear()


async def probe_source(entry: ComfyUISource, *, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """Read-only probe; never enqueues jobs and never mutates the active source.

    Two recognized shapes are accepted, both fail closed:
    - native direct: /object_info carries loader enums with the exact 4B assets;
    - canonical private bridge: /object_info returns empty objects for the
      loader nodes and the exact assets are verified by one additional
      read-only GET of /flux_klein/models on the same approved route.
    Malformed, failed or missing-node responses never fall back; the aggregate
    stays at two short GETs (no redirects, no environment proxies).
    """

    started = time.monotonic()
    try:
        async with httpx.AsyncClient(
            timeout=PROBE_TIMEOUT_SECONDS, follow_redirects=False, trust_env=False, transport=transport,
        ) as client:
            response = await client.get(f"{entry.base_url}/object_info")
    except Exception as exc:
        return {
            "ok": False,
            "sourceId": entry.id,
            "detail": f"Источник «{entry.label}» не отвечает ({type(exc).__name__}). Проверьте, что ComfyUI запущен и его приватный адрес доступен с сервера ИЗО.",
        }
    if 300 <= response.status_code < 400:
        return {
            "ok": False,
            "sourceId": entry.id,
            "detail": f"Источник «{entry.label}» перенаправляет запрос (/object_info → HTTP {response.status_code}). Разрешены только прямые приватные маршруты без редиректов.",
        }
    if response.status_code >= 400:
        return {
            "ok": False,
            "sourceId": entry.id,
            "detail": f"ComfyUI источника «{entry.label}» ответил ошибкой HTTP {response.status_code}. Проверьте состояние источника и повторите проверку.",
        }
    try:
        payload = response.json()
    except ValueError:
        return {"ok": False, "sourceId": entry.id, "detail": f"Источник «{entry.label}» вернул не-JSON на /object_info. Проверьте, что по адресу работает именно ComfyUI."}
    if not isinstance(payload, dict):
        payload = {}
    missing_nodes = sorted(NATIVE_T2I_NODE_CLASSES - set(payload.keys()))
    if missing_nodes:
        return {
            "ok": False,
            "sourceId": entry.id,
            "detail": f"Проверка не пройдена: на источнике «{entry.label}» нет нативных узлов ComfyUI: {', '.join(missing_nodes)}. Установите нативный FLUX.2 комплект и повторите проверку.",
        }
    if canonical_shape(payload):
        result = await probe_canonical_bridge(
            entry.id, entry.label, entry.base_url, started, PROBE_TIMEOUT_SECONDS, transport=transport,
        )
        if result.get("ok"):
            _PROBE_CACHE[entry.id] = (time.monotonic() + PROBE_TTL_SECONDS, entry.base_url)
        return result
    missing_assets = []
    if not _loader_choice(payload, "UNETLoader", "unet_name", lambda name: name == APPROVED_UNET):
        missing_assets.append(APPROVED_UNET)
    if not _loader_choice(payload, "CLIPLoader", "clip_name", _clip_approved):
        missing_assets.append(f"{APPROVED_CLIP_PREFIX}*{APPROVED_CLIP_SUFFIX}")
    if not _loader_choice(payload, "VAELoader", "vae_name", lambda name: name == APPROVED_VAE):
        missing_assets.append(APPROVED_VAE)
    if missing_assets:
        return {
            "ok": False,
            "sourceId": entry.id,
            "detail": f"Проверка не пройдена: на источнике «{entry.label}» нет точных утверждённых моделей FLUX.2 4B: {', '.join(missing_assets)}. Загрузите их в хранилище моделей ComfyUI и повторите проверку.",
        }
    _PROBE_CACHE[entry.id] = (time.monotonic() + PROBE_TTL_SECONDS, entry.base_url)
    return {
        "ok": True,
        "sourceId": entry.id,
        "detail": "Нативные узлы ComfyUI и утверждённые модели FLUX.2 4B подтверждены. Можно сохранять.",
        "latencyMs": int((time.monotonic() - started) * 1000),
        "checkedAt": datetime.now(timezone.utc).isoformat(),
    }


def read_saved(db: Callable[[], sqlite3.Connection]) -> dict[str, Any]:
    try:
        with db() as conn:
            row = conn.execute("SELECT value_json FROM admin_settings WHERE key = ?", (SETTINGS_KEY,)).fetchone()
        if row is not None:
            value = json.loads(row["value_json"] or "{}")
            return value if isinstance(value, dict) else {}
    except Exception:
        pass
    return {}


def compute_status(*, db: Callable[[], sqlite3.Connection], runtime_base_url: str, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    entries, registry_error = load_registry(env)
    saved = read_saved(db)
    saved_id = str(saved.get("sourceId") or "") or None
    enrolled = next((entry for entry in entries if entry.id == saved_id and entry.base_url == saved.get("baseUrl") == runtime_base_url), None)
    return {
        "registryConfigured": registry_error is None,
        "registryError": registry_error,
        "sources": [entry.public() for entry in entries],
        "active": {
            "sourceId": enrolled.id if enrolled else None,
            "label": enrolled.label if enrolled else None,
            "baseUrl": runtime_base_url,
            "isDeploymentDefault": enrolled is None,
            "savedSourceUnenrolled": bool(saved_id and enrolled is None),
        },
        "revision": int(saved.get("revision") or 0),
        "probe": next((state for entry in entries if (state := probe_state(entry.id)) is not None), None),
    }


def activate(
    db: Callable[[], sqlite3.Connection],
    *,
    entries: list[ComfyUISource],
    label: Any,
    address: Any,
    revision: Any,
    actor_internal_user_id: str | None,
    audit: Callable[..., None],
    apply_base_url: Callable[[str], None],
    current_base_url: Callable[[], str],
    request: Any = None,
) -> dict[str, Any]:
    """Atomically persist the activated source and rebind dispatch in ONE transaction.

    The idle gate, the settings upsert, the audit row and the process-global
    dispatch rebind all happen while the SQLite write lock is held, so job
    admission (which commits its jobs row before enqueue) can never interleave
    with the switch: jobs admitted earlier are counted and block, jobs admitted
    later are dispatched against the new URL. On any failure the previous
    runtime URL is restored and nothing is persisted.
    """

    topology_error = deployment_topology_error()
    if topology_error is not None:
        raise ComfyUISourceError(503, topology_error)
    entry = resolve_source(entries, label, address)
    if not probe_is_fresh(entry.id, entry.base_url):
        raise ComfyUISourceError(
            409,
            f"Сначала выполните успешную проверку источника «{entry.label}» (кнопка «Проверить»): "
            "свежая проба этого источника обязательна перед сохранением.",
        )
    try:
        requested_revision = int(revision)
    except (TypeError, ValueError):
        raise ComfyUISourceError(400, "Некорректная ревизия конфигурации. Обновите страницу и повторите.") from None
    rebound = False
    with db() as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            previous_runtime_url = current_base_url()
            row = conn.execute("SELECT value_json FROM admin_settings WHERE key = ?", (SETTINGS_KEY,)).fetchone()
            try:
                saved = json.loads(row["value_json"] or "{}") if row is not None else {}
            except (json.JSONDecodeError, ValueError):
                saved = {}
            if not isinstance(saved, dict):
                saved = {}
            current_revision = int(saved.get("revision") or 0)
            if requested_revision != current_revision:
                raise ComfyUISourceError(
                    409,
                    "Конфигурация источника устарела: её уже сохраняли после загрузки страницы. "
                    "Обновите страницу и повторите проверку и сохранение.",
                )
            terminals = ", ".join("?" for _ in TERMINAL_JOB_STATUSES)
            active_count = int(conn.execute(
                f"SELECT COUNT(*) AS n FROM jobs WHERE status NOT IN ({terminals})", TERMINAL_JOB_STATUSES,
            ).fetchone()["n"])
            if active_count:
                raise ComfyUISourceError(
                    409,
                    f"Сохранение заблокировано: выполняются активные задачи ({active_count}). "
                    "Дождитесь их завершения и повторите — активные задачи не прерываются и не переназначаются.",
                )
            previous = {
                "sourceId": saved.get("sourceId"),
                "label": saved.get("label"),
                "baseUrl": saved.get("baseUrl"),
                "revision": current_revision,
            } if saved else None
            now_iso = datetime.now(timezone.utc).isoformat()
            payload = {
                "sourceId": entry.id,
                "label": entry.label,
                "baseUrl": entry.base_url,
                "revision": current_revision + 1,
                "activatedAt": now_iso,
                "previous": previous,
            }
            conn.execute(
                "INSERT INTO admin_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
                (SETTINGS_KEY, json.dumps(payload, ensure_ascii=False), now_iso),
            )
            audit(
                conn,
                "admin_comfyui_source_activate",
                actor_internal_user_id=actor_internal_user_id,
                entity_type="system",
                entity_id="comfyui-source",
                before=previous,
                after={"sourceId": entry.id, "label": entry.label, "baseUrl": entry.base_url, "revision": payload["revision"]},
                request=request,
            )
            rebound = True
            apply_base_url(entry.base_url)
            conn.execute("COMMIT")
        except BaseException:
            if rebound:
                apply_base_url(previous_runtime_url)
            conn.execute("ROLLBACK")
            raise
    return payload


def apply_saved_comfyui_source_at_startup(
    db: Callable[[], sqlite3.Connection],
    apply_base_url: Callable[[str], None],
    *,
    log: Callable[[str], None] | None = None,
) -> ComfyUISource | None:
    """Re-apply the enrolled saved source at boot; the env default stays until then. Never raises."""

    try:
        entries, registry_error = load_registry()
        if registry_error is not None:
            return None
        saved = read_saved(db)
        entry = next((item for item in entries if item.id == saved.get("sourceId") and item.base_url == saved.get("baseUrl")), None)
        if entry is None:
            return None
        apply_base_url(entry.base_url)
        if log is not None:
            log(f"comfyui source: активирован сохранённый источник {entry.id} ({entry.base_url})")
        return entry
    except Exception:
        return None
