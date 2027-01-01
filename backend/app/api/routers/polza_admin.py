"""Trusted-admin Polza credentials and draft pricing; no paid routing."""

from __future__ import annotations

import os
import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from ...integrations.polza_balance import check_polza_key
from ...integrations.polza_studio import Relay, enabled as studio_enabled
from ...services import polza_studio, polza_image_runtime, runtime_health
from ...integrations.polza_health import for_application
from ...security.secret_store import SecretStoreError
from ...services import polza_catalog, polza_retail_admin
from ...services.polza_catalog import PolzaCatalogError
from ...services import polza_draft_recommendations
from ...services import polza_admin_qa_estimate as qa
from ...services.polza_retail_admin import PolzaRetailAdminError
from ...services import polza_image_policy_admin, polza_image_quote, polza_video_runtime, polza_video_sale

KEY_NAME = "polza_api_key"
SETTINGS_KEY = "polza_text_pricing_draft_v1"
MARGIN_KEY = "polza_target_margin_bps_v1"
KEY = re.compile(r"pza_[A-Za-z0-9_-]{8,508}")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
PRICE = re.compile(r"(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,8})?")
PRICE_FIELDS = ("costIn", "costOut", "priceIn", "priceOut")


def result(payload: dict[str, Any]) -> JSONResponse:
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


async def read_json(request: Request, limit: int) -> dict:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "POLZA_JSON_REQUIRED")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "POLZA_REQUEST_TOO_LARGE")
        body.extend(chunk)
    try:
        value = json.loads(body)
        if isinstance(value, dict):
            return value
    except (ValueError, RecursionError):
        pass
    raise HTTPException(422, "POLZA_INVALID_REQUEST")


def validate_pricing(payload: dict) -> tuple[int, list[dict]]:
    revision, rows = payload.get("revision"), payload.get("rows")
    if (set(payload) != {"revision", "rows"} or type(revision) is not int
            or not 0 <= revision < 2**53 - 1 or not isinstance(rows, list) or len(rows) > 120):
        raise HTTPException(422, "POLZA_INVALID_PRICING")
    ids: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"modelId", *PRICE_FIELDS}:
            raise HTTPException(422, "POLZA_INVALID_PRICE_ROW")
        model = row["modelId"]
        if not isinstance(model, str) or not MODEL.fullmatch(model) or model.lower() in ids:
            raise HTTPException(422, "POLZA_INVALID_MODEL_ID")
        ids.add(model.lower())
        for field in PRICE_FIELDS:
            value = row[field]
            if value is not None and (not isinstance(value, str) or not PRICE.fullmatch(value)):
                raise HTTPException(422, "POLZA_INVALID_PRICE_ROW")
    return revision, rows


def _pricing(conn: Any) -> dict:
    row = conn.execute("SELECT value_json FROM admin_settings WHERE key = ?", (SETTINGS_KEY,)).fetchone()
    if row is None:
        return {"revision": 0, "rows": []}
    try:
        value = json.loads(row[0])
        if isinstance(value, dict):
            validate_pricing(value)
            return value
    except (ValueError, HTTPException):
        pass
    raise HTTPException(503, "POLZA_SETTINGS_UNAVAILABLE")


def _target_margin(conn: Any) -> int:
    row = conn.execute("SELECT value_json FROM admin_settings WHERE key = ?", (MARGIN_KEY,)).fetchone()
    if row is None:
        return 4000
    try:
        value = json.loads(row[0])
        if type(value) is int and 0 <= value < 10000:
            return value
    except ValueError:
        pass
    raise HTTPException(503, "POLZA_MARGIN_UNAVAILABLE")


def create_polza_admin_router(
    deps: Any, probe: Callable[[str], Awaitable[dict]] = check_polza_key,
    catalog_fetch: Callable[[], Awaitable[list[dict]]] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/polza")

    def get_key() -> str:
        try:
            return deps.secret_get(KEY_NAME) or ""
        except SecretStoreError:
            raise HTTPException(503, "POLZA_SECRET_STORE_UNAVAILABLE") from None

    async def current_key() -> str:
        return await asyncio.to_thread(get_key)

    def audit(conn: Any, actor: dict, action: str, request: Request, after: dict) -> None:
        deps.record_audit(
            conn, "admin_polza_" + action, actor_internal_user_id=actor.get("internal_user_id"),
            entity_type="provider_config", entity_id="polza", after=after, request=request,
        )

    @router.get("/settings")
    async def settings(request: Request) -> JSONResponse:
        deps.require_admin(request)
        configured = bool(await asyncio.to_thread(get_key))
        with closing(deps.db()) as conn, conn:
            return result({"configured": configured, "pricing": _pricing(conn), "targetMarginBps": _target_margin(conn)})

    @router.put("/target-margin")
    async def set_target_margin(request: Request) -> JSONResponse:
        actor = deps.require_admin(request)
        payload = await read_json(request, 128)
        value = payload.get("targetMarginBps")
        if set(payload) != {"targetMarginBps"} or type(value) is not int or not 0 <= value < 10000:
            raise HTTPException(422, "POLZA_INVALID_MARGIN")
        with closing(deps.db()) as conn, conn:
            conn.execute(
                "INSERT INTO admin_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                (MARGIN_KEY, json.dumps(value), datetime.now(timezone.utc).isoformat()),
            )
            audit(conn, actor, "target_margin_saved", request, {"targetMarginBps": value})
        return result({"targetMarginBps": value})

    @router.put("/key")
    async def save(request: Request) -> JSONResponse:
        actor = deps.require_admin(request)
        payload = await read_json(request, 2048)
        value = payload.get("key")
        key = value.strip() if isinstance(value, str) else ""
        if set(payload) != {"key"} or not KEY.fullmatch(key):
            raise HTTPException(422, "POLZA_KEY_FORMAT_INVALID")
        try:
            await asyncio.to_thread(deps.secret_set, KEY_NAME, key)
        except SecretStoreError:
            raise HTTPException(503, "POLZA_KEY_SAVE_UNCONFIRMED") from None
        for_application(request.app.state).invalidate()
        with closing(deps.db()) as conn, conn:
            audit(conn, actor, "key_saved", request, {"configured": True})
        return result({"configured": True})

    @router.delete("/key")
    async def remove(request: Request) -> JSONResponse:
        actor = deps.require_admin(request)
        try:
            await asyncio.to_thread(deps.secret_delete, KEY_NAME)
        except SecretStoreError:
            raise HTTPException(503, "POLZA_KEY_DELETE_UNCONFIRMED") from None
        for_application(request.app.state).invalidate()
        with closing(deps.db()) as conn, conn:
            audit(conn, actor, "key_removed", request, {"configured": False})
        return result({"configured": False})

    @router.post("/key/check")
    async def check(request: Request) -> JSONResponse:
        deps.require_admin(request)
        sample = await for_application(request.app.state).refresh(current_key, probe)
        return result(sample.legacy(sample.status != "NO_KEY"))

    @router.get("/health")
    async def health_status(request: Request) -> JSONResponse:
        deps.require_admin(request)
        if request.query_params.get("view") == "workers":
            return result(runtime_health.worker_report(request.app))
        return await provider_health(request)

    @router.put("/pricing")
    async def save_pricing(request: Request) -> JSONResponse:
        actor = deps.require_admin(request)
        body = await read_json(request, 65_536)
        try:
            recommendations = polza_draft_recommendations.parse_recommendations(body.pop("recommendations", []))
        except polza_draft_recommendations.RecommendationError as exc:
            raise HTTPException(422, str(exc)) from None
        rev, rows = validate_pricing(body)
        value = {"revision": rev + 1, "rows": rows}
        with closing(deps.db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if _pricing(conn)["revision"] != rev:
                raise HTTPException(409, "POLZA_PRICING_STALE")
            if recommendations:
                try:
                    polza_draft_recommendations.require_current_recommendations(
                        polza_catalog.catalog_state(conn), rows, recommendations,
                    )
                except PolzaCatalogError:
                    raise HTTPException(409, "POLZA_RECOMMENDATION_STALE") from None
                except polza_draft_recommendations.RecommendationError as exc:
                    status = 409 if str(exc) == "POLZA_RECOMMENDATION_STALE" else 422
                    raise HTTPException(status, str(exc)) from None
            conn.execute(
                "INSERT INTO admin_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                (SETTINGS_KEY, json.dumps(value, separators=(",", ":")), datetime.now(timezone.utc).isoformat()),
            )
            audit(conn, actor, "pricing_saved", request, {"revision": rev + 1, "modelCount": len(rows)})
        return result({"pricing": value})

    @router.get("/catalog")
    async def catalog(request: Request) -> JSONResponse:
        deps.require_admin(request)
        with closing(deps.db()) as conn, conn:
            try:
                return result({"catalog": polza_catalog.catalog_state(conn)})
            except PolzaCatalogError as exc:
                raise HTTPException(exc.status_code or 503, exc.code) from None

    @router.post("/catalog/refresh")
    async def catalog_refresh(request: Request) -> JSONResponse:
        actor = deps.require_admin(request)
        now = datetime.now(timezone.utc).isoformat()
        try:
            rows = await (catalog_fetch or polza_catalog.fetch_private_catalog)()
        except (PolzaCatalogError, ValueError) as exc:
            code = getattr(exc, "code", None) or "POLZA_CATALOG_UNREACHABLE"
            try:
                with closing(deps.db()) as conn, conn:
                    conn.execute("BEGIN IMMEDIATE")
                    polza_catalog.record_refresh_failure(conn, code, now=now)
                    audit(conn, actor, "catalog_refresh_failed", request, {"code": code})
            except PolzaCatalogError:
                raise HTTPException(503, "POLZA_CATALOG_SETTINGS_UNAVAILABLE") from None
            raise HTTPException(502, code) from None
        try:
            with closing(deps.db()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                state = polza_catalog.save_refreshed(conn, rows, now=now)
                audit(conn, actor, "catalog_refreshed", request, {"modelCount": len(rows), "fetchedAt": now})
        except PolzaCatalogError:
            raise HTTPException(503, "POLZA_CATALOG_SETTINGS_UNAVAILABLE") from None
        return result({"catalog": state})

    @router.get("/catalog-access")
    async def get_catalog_access(request: Request):
        from ...services import polza_catalog_access
        deps.require_admin(request)
        with closing(deps.db()) as conn, conn:
            conn.execute("BEGIN")
            snapshot = polza_catalog_access.state(conn)
        from ...services import polza_catalog_autorefresh
        return result({**snapshot, "autoRefresh": polza_catalog_autorefresh.OWNER.running,
                       "catalogChat": polza_retail_admin.catalog_chat_enabled()})

    @router.put("/catalog-access")
    async def set_catalog_access(request: Request):
        from ...services import polza_catalog_access
        actor = deps.require_admin(request)
        payload = await read_json(request, 4096)
        with closing(deps.db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            entry = polza_catalog_access.select(conn, payload)
            audit(conn, actor, "catalog_target", request, {"model": payload["model"], **entry})
            return result(entry)

    @router.get("/studio-policy")
    async def get_studio(request: Request):
        deps.require_admin(request)
        health = for_application(request.app.state)
        status, modes, secret = await studio_runtime(health)

        with closing(deps.db()) as conn:
            data = polza_studio.admin_rows(conn, deps.openrouter_economy_settings)
        if status == "ready":
            for entry in data.values():
                mark_studio_limit(entry, health, secret)
        return result({
            "models": data, "runtime": status, "videoModes": modes,
        })

    @router.put("/studio-policy")
    async def save_studio(request: Request):
        actor = deps.require_admin(request)
        payload = await read_json(request, 4096)
        with closing(deps.db()) as conn, conn:
            updated, entry = publish_studio(conn, payload)
            audit(conn, actor, "studio_policy", request, {"model": payload["model"], **updated})
        await mark_saved_limit(request, entry)
        return result(entry)

    @router.post("/studio-review/undelivered")
    async def resolve_studio(request: Request):
        from ...services.polza_studio_jobs import resolve_review
        actor=deps.require_admin(request)
        payload=await read_json(request,1024)
        if (not isinstance(payload,dict) or set(payload)!={"id","reference","supplierCostRub"}
                or not all(isinstance(v,str) for v in payload.values())
                or not re.fullmatch(r"pzs_[a-f0-9]{40}",payload["id"])
                or not re.fullmatch(r"[a-zA-Z0-9_-]{8,64}",payload["reference"])
                or not re.fullmatch(r"[0-9]{1,6}(?:[.][0-9]{1,8})?",payload["supplierCostRub"])):
            raise HTTPException(422,"POLZA_STUDIO_REVIEW_INVALID")
        with closing(deps.db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            changed=resolve_review(conn,payload["id"],payload["reference"],payload["supplierCostRub"])
            if changed:
                audit(conn,actor,"studio_undelivered",request,payload)
            return result({"resolved":True,"changed":changed})

    def image_state(conn: Any, state: dict) -> dict:
        if state["model"] == polza_image_quote.NANO_BANANA_ID:
            state = state | {"routeReady": os.getenv("IZO_POLZA_NANO_BANANA_ADMISSION_ENABLED") == "1"
                             and os.getenv("IZO_POLZA_IMAGE_ADMISSION_ENABLED") == "1"}
        try:
            cost, revision, observed = polza_image_quote.supplier_image_quote(conn, model_id=state["model"])
            return state | {"supplierRub": format(cost, "f"), "catalogRevision": revision, "pricingObservedAt": observed}
        except (ValueError, PolzaCatalogError):
            return state | {"supplierRub": None, "catalogRevision": None, "pricingObservedAt": None}

    inline_media_fields = {"enabled", "plans", "retailRub"}
    reprice_media_fields = inline_media_fields | {"repriceSupplierRub"}
    first_price_fields = inline_media_fields | {"previewQuoteRub"}

    def is_inline_media(raw: Any) -> bool:
        return type(raw) is dict and set(raw) in (inline_media_fields, reprice_media_fields, first_price_fields)

    def media_quick_policy(conn: Any, raw: dict, previous: dict, *, video: bool, model_id: str = polza_image_quote.MODEL_ID) -> dict:
        reprice = "repriceSupplierRub" in raw
        set_initial_cap = raw["enabled"] is True and not previous.get("supplierCapRub")
        if "previewQuoteRub" in raw and not set_initial_cap:
            raise HTTPException(422, "POLZA_MEDIA_REPRICE_SEPARATE")
        full = previous | {key: raw[key] for key in inline_media_fields}
        if reprice and (not previous.get("retailRub") or raw["enabled"] is not previous["enabled"]
                        or raw["plans"] != previous["plans"]):
            raise HTTPException(422, "POLZA_MEDIA_REPRICE_SEPARATE")
        if not reprice and previous.get("retailRub") and raw["retailRub"] != previous["retailRub"]:
            raise HTTPException(422, "POLZA_MEDIA_REPRICE_SEPARATE")
        if raw["enabled"] is not True and not reprice:
            return full
        if not full.get("creditRub"):
            try:
                credit = Decimal(str(deps.openrouter_economy_settings()["tokenRub"]))
                if not credit.is_finite() or not Decimal("0.01") <= credit <= Decimal(100000):
                    raise ValueError
                full["creditRub"] = format(credit.quantize(Decimal("0.00000001")).normalize(), "f")
            except (AttributeError, ArithmeticError, KeyError, TypeError, ValueError):
                raise HTTPException(503, "POLZA_MEDIA_ECONOMY_UNAVAILABLE") from None
        if reprice or set_initial_cap:
            try:
                limit = (polza_video_sale.confirmed_quote(conn).highest_known_clip_rub if video
                         else polza_image_quote.supplier_image_quote(conn, model_id=model_id)[0])
            except (ValueError, PolzaCatalogError):
                raise HTTPException(422, "POLZA_MEDIA_SUPPLIER_PRICE_UNCONFIRMED") from None
            if reprice or set_initial_cap:
                # Compare to the price read under this PUT's BEGIN IMMEDIATE.
                try:
                    quoted = raw.get("repriceSupplierRub" if reprice else "previewQuoteRub")
                    if type(quoted) is not str or len(quoted) > 24 or Decimal(quoted) != limit:
                        raise ValueError
                except (ArithmeticError, ValueError):
                    raise HTTPException(409, "POLZA_MEDIA_SUPPLIER_PRICE_CHANGED") from None
            full["supplierCapRub"] = format(limit, "f")
        return full

    @router.get("/qa-image-estimate")
    async def qa_image_estimate(request: Request) -> JSONResponse:
        """Read-only supplier cost of one Nano Banana 3 test; never a dispatch."""
        deps.require_admin(request)
        # Strict allowlist: price, route, mode and identity stay server-owned.
        items = request.query_params.multi_items()
        params = dict(items)
        revision = params.get("revision", "")
        if (len({key for key, _ in items}) != len(items)
                or set(params) != {"revision", "resolution", "budgetRub"}
                or not re.fullmatch(r"[1-9][0-9]{0,15}", revision)
                or int(revision) >= 2**53 - 1
                or params.get("resolution") not in qa.VALID_RESOLUTIONS):
            raise HTTPException(422, "POLZA_QA_QUERY_INVALID")
        with closing(deps.db()) as conn:
            try:
                state = polza_catalog.catalog_state(conn)
            except PolzaCatalogError as exc:
                raise HTTPException(exc.status_code or 503, exc.code) from None
        estimate = qa.estimate_admin_qa_cost_from_catalog(
            state=state, expected_revision=int(revision), resolution=params["resolution"],
            actor_role="admin", budget_max_rub=params.get("budgetRub"),
        )
        # Only an exact revision mismatch is a conflict; other blockers are safe facts.
        stale = estimate.blocker_code == "POLZA_QA_CATALOG_REVISION_STALE"
        payload = {"canEstimate": estimate.can_estimate,
                   "estimatedCostRub": format(estimate.estimated_cost_rub, "f") if estimate.estimated_cost_rub is not None else None,
                   "canDispatch": False, "blocker": estimate.blocker_code, "catalogRevision": state["revision"]}
        if stale:
            return JSONResponse(payload, status_code=409, headers={"Cache-Control": "no-store"})
        return result(payload)

    @router.get("/image-policy")
    async def get_image_policy(request: Request) -> JSONResponse:
        deps.require_admin(request)
        model_id = request.query_params.get("model", polza_image_quote.MODEL_ID)
        with closing(deps.db()) as conn:
            try:
                state = image_state(conn, polza_image_policy_admin.read_policy(conn, model_id=model_id))
            except polza_image_policy_admin.ImagePolicyError as exc:
                raise HTTPException(exc.status_code, exc.code) from None
        if os.getenv("IZO_POLZA_IMAGE_ADMISSION_ENABLED") != "1" or not state.get("routeReady", True):
            stage = "image_disabled"
        elif not await current_key():
            stage = "key_missing"
        elif not await polza_image_runtime.app_submit_ready(get_key):
            stage = "relay_not_ready"
        elif model_id == polza_image_quote.NANO_BANANA_ID and os.getenv("IZO_POLZA_NANO_BANANA_QA_OWNER"):
            stage = "qa_only"
        else:
            stage = "ready"
        return result({**state, "runtimeState": stage})

    @router.put("/image-policy")
    async def put_image_policy(request: Request) -> JSONResponse:
        actor = deps.require_admin(request)
        payload = await read_json(request, 4096)
        model_id = request.query_params.get("model", polza_image_quote.MODEL_ID)
        if model_id == polza_image_quote.NANO_BANANA_ID and isinstance(payload.get("policy"), dict) and payload["policy"].get("enabled") is True:
            if (os.getenv("IZO_POLZA_NANO_BANANA_ADMISSION_ENABLED") != "1"
                    or os.getenv("IZO_POLZA_IMAGE_ADMISSION_ENABLED") != "1"):
                raise HTTPException(503, "POLZA_IMAGE_ROUTE_DISABLED")
        with closing(deps.db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if is_inline_media(payload.get("policy")):
                    current = polza_image_policy_admin.read_policy(conn, model_id=model_id)
                    if payload.get("revision") != current["revision"]:
                        raise HTTPException(409, "POLZA_IMAGE_CONFIG_STALE")
                    payload = {**payload, "policy": media_quick_policy(conn, payload["policy"], current["policy"], video=False, model_id=model_id)}
                state = polza_image_policy_admin.save_policy(
                    conn, payload, now_iso=datetime.now(timezone.utc).isoformat(),
                    audit=lambda policy: audit(conn, actor, "image_policy_saved", request,
                        policy if model_id == polza_image_quote.MODEL_ID else policy | {"model": model_id}),
                    model_id=model_id,
                )
                return result(image_state(conn, state))
            except polza_image_policy_admin.ImagePolicyError as exc:
                raise HTTPException(exc.status_code, exc.code) from None

    def video_state(conn: Any, item: tuple[str,dict]) -> dict:
        revision, policy = item
        public = {"revision":revision,"policy":policy,"model":polza_video_sale.MODEL,
                  "supplierRub":None,"maximumKnownRub":None,"pricingObservedAt":None,"runtimeState":polza_video_runtime.admin_runtime_state()}
        try:
            proof = polza_video_sale.confirmed_quote(conn)
            public.update(supplierRub=format(proof.clip_rub,"f"),maximumKnownRub=format(proof.highest_known_clip_rub,"f"),
                          pricingObservedAt=polza_catalog.catalog_state(conn)["fetchedAt"])
        except (ValueError,PolzaCatalogError):
            pass
        return public

    @router.get("/video-policy")
    async def get_video_policy(request: Request) -> JSONResponse:
        deps.require_admin(request)
        with closing(deps.db()) as conn, conn:
            try:
                return result(video_state(conn,polza_video_sale.read_policy(conn)))
            except (ValueError,RecursionError):
                raise HTTPException(503,"VIDEO_POLICY_INVALID") from None

    @router.put("/video-policy")
    async def put_video_policy(request: Request) -> JSONResponse:
        actor = deps.require_admin(request)
        payload = await read_json(request,4096)
        if set(payload) != {"revision","policy"}:
            raise HTTPException(422,"VIDEO_POLICY_INVALID")
        with closing(deps.db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if is_inline_media(payload.get("policy")):
                    current_rev, policy = polza_video_sale.read_policy(conn)
                    if payload["revision"] != current_rev:
                        raise HTTPException(409, "VIDEO_POLICY_STALE")
                    payload = {**payload, "policy": media_quick_policy(conn, payload["policy"], policy, video=True)}
                updated = polza_video_sale.write_policy(
                    conn,payload["revision"],payload["policy"],now_iso=datetime.now(timezone.utc).isoformat(),
                    audit=lambda policy:audit(conn,actor,"video_policy_saved",request,policy),
                )
            except (ValueError,RecursionError) as exc:
                known = {"VIDEO_POLICY_STALE","VIDEO_POLICY_UNCONFIRMED","VIDEO_POLICY_INVALID","VIDEO_PRICE_UNCONFIRMED"}
                code = str(exc) if str(exc) in known else "VIDEO_POLICY_INVALID"
                raise HTTPException(409 if code == "VIDEO_POLICY_STALE" else 422,code) from None
            return result(video_state(conn,updated))

    @router.get("/retail")
    async def get_retail(request: Request) -> JSONResponse:
        deps.require_admin(request)
        with closing(deps.db()) as conn, conn:
            try:
                revision, rows = polza_retail_admin.read_retail(conn)
                return result({"ok": True, "retail": {"revision": revision, "rows": rows},
                               "routedModels": polza_retail_admin.routed_retail_models(conn)})
            except PolzaRetailAdminError as exc:
                raise HTTPException(exc.status_code, exc.code) from None

    @router.put("/retail")
    async def put_retail(request: Request) -> JSONResponse:
        actor = deps.require_admin(request)
        payload = await read_json(request, 8192)

        # Validate exact top-level structure
        if set(payload) != {"revision", "modelId", "entry"}:
            raise HTTPException(422, "POLZA_RETAIL_INVALID_REQUEST")

        revision = payload.get("revision")
        model_id = payload.get("modelId")
        entry = payload.get("entry")

        if not isinstance(revision, str):
            raise HTTPException(422, "POLZA_RETAIL_INVALID_REVISION")
        if not isinstance(model_id, str):
            raise HTTPException(422, "POLZA_RETAIL_INVALID_MODEL_ID")

        with closing(deps.db()) as conn, conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                # Retail revision covers saved rules only. Check both inputs to
                # quick prices in the same transaction as the write.
                reviewed = request.headers.get("X-IZO-Polza-Pricing")
                if reviewed is not None:
                    catalog = polza_catalog.catalog_state(conn)
                    if catalog.get("lastError") or reviewed != f"{catalog['revision']}:{_target_margin(conn)}":
                        raise HTTPException(409, "POLZA_RETAIL_STALE")
                new_rev, rows = polza_retail_admin.write_retail(
                    conn,
                    revision=revision,
                    model_id=model_id,
                    entry=entry,
                    actor=actor,
                    request=request,
                    record_audit_fn=deps.record_audit,
                    economy=getattr(deps, "openrouter_economy_settings", None),
                )
                return result({"ok": True, "retail": {"revision": new_rev, "rows": rows},
                               "routedModels": polza_retail_admin.routed_retail_models(conn)})
            except PolzaRetailAdminError as exc:
                raise HTTPException(exc.status_code, exc.code) from None

    async def studio_runtime(health):
        if not studio_enabled():
            return "disabled", None, ""
        secret = await current_key()
        client = Relay(secret)
        if not await client.ready():
            return "relay_offline", None, ""
        await health.refresh(current_key, probe)
        modes = None
        if polza_studio.independent_video():
            modes = await client.video_modes()
            modes["frame"] = modes["frame"] and os.getenv("IZO_POLZA_STUDIO_I2V_ENABLED") == "1"
        return "ready", modes, secret

    def publish_studio(conn, payload):
        conn.execute("BEGIN IMMEDIATE")
        updated = polza_studio.publish(conn, payload, deps.openrouter_economy_settings)
        rows = polza_studio.admin_rows(conn, deps.openrouter_economy_settings)
        return updated, rows[payload["model"]]

    async def mark_saved_limit(request, entry):
        # A batch save must not issue a remote check for every row or depend
        # on one succeeding after the settings transaction has committed.
        if studio_enabled():
            try:
                secret = await current_key()
            except HTTPException:
                secret = ""
            mark_studio_limit(entry, for_application(request.app.state), secret)

    def mark_studio_limit(entry, health, secret):
        # Response-only diagnostics. Never persist transient health in the
        # policy, quote, revision or audit record.
        quote = entry["quote"]
        if not quote or entry["blockedBy"]:
            return
        sample = health.current(secret)
        if sample is None:
            entry["blockedBy"] = "Доступность не подтверждена. Обновите проверку."
        elif sample.status not in {"OK", "LIMIT_EXHAUSTED", "SPENDABLE_ZERO"}:
            entry["blockedBy"] = "Не удалось подтвердить ключ или баланс. Проверьте подключение."
        elif not health.allows_new(secret, polza_studio.money(quote["cost"])):
            entry["blockedBy"] = "Недостаточно средств или лимита ключа для этой модели."

    async def provider_health(request: Request) -> JSONResponse:
        health = for_application(request.app.state)
        await health.refresh(current_key, probe)
        return result(health.admin(await current_key()))

    return router
