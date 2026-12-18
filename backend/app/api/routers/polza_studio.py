"""Account-scoped additional Polza media. No paid actions on GET."""
from __future__ import annotations

import asyncio
import os
import re
from contextlib import closing

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from ...integrations import polza_studio as transport, polza_tools
from ...integrations.polza_balance import check_polza_key
from ...integrations.polza_health import for_application
from ...security.secret_store import SecretStoreError
from ...services import polza_studio as policy, polza_studio_jobs as jobs


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model: str = Field(max_length=128)
    frame: str | None = Field(default=None, max_length=4200000)
    uploads: dict[str,str] = Field(default_factory=dict, max_length=3)
    question: str = Field(default="", max_length=240)
    prompt: str = Field(min_length=0, max_length=1024)
    quote: str = Field(pattern=r"^[a-f0-9]{64}$")


def create_studio_router(connect, require_user, verify, debit, economy, key, storage,
                         relay=transport.Relay, probe=check_polza_key, reconcile=None):
    router = APIRouter(prefix="/api/polza/studio")

    def session(request):
        user = require_user(request)
        if request.headers.get("X-IZO-Studio-Owner") != user["internal_user_id"]:
            raise HTTPException(409, "POLZA_STUDIO_ACCOUNT_CHANGED")
        return user

    def get_key():
        try:
            return key() or ""
        except SecretStoreError:
            return ""

    def lookup(owner, ident):
        with closing(connect()) as conn:
            job = jobs.read(conn, owner, ident)
        if not job:
            raise HTTPException(404, "POLZA_STUDIO_MISSING")
        return job

    async def gateway(request):
        secret = await asyncio.to_thread(get_key)
        client = relay(secret)
        if not await client.ready():
            raise HTTPException(503, "POLZA_STUDIO_OFFLINE")
        health = for_application(request.app.state)

        async def current():
            return await asyncio.to_thread(get_key)

        # ProviderHealth bounds and coalesces cold probes. A pending probe is
        # not evidence that an otherwise eligible account has no models.
        await health.refresh(current, probe)

        return client, lambda price: health.allows_new(secret, policy.money(price["cost"]))

    @router.get("/offers")
    async def offers(request: Request, response: Response):
        response.headers["Cache-Control"] = "private, no-store"
        owner = session(request)["legacy_user_id"]

        def published():
            with closing(connect()) as conn:
                offers = policy.available(conn, owner, economy)
                locks = policy.locked_catalogue(conn, owner, economy)
                return offers, locks

        available, locked = await asyncio.to_thread(published)
        if not available and not locked:
            return {"items": []}
        client, permits = await gateway(request)
        modes = None
        quotes = [*available.values(), *(row[0] for row in locked.values())]
        if policy.independent_video() and any(q["kind"] == "video" for q in quotes):
            modes = await client.video_modes()

        # A tariff, price or publication can change while the shared probe runs.
        fresh, fresh_locked = await asyncio.to_thread(published)
        unchanged = [
            quote for model, quote in available.items()
            if fresh.get(model) == quote
        ]
        locked_rows = locked_offer_views(
            (row for model, row in locked.items() if fresh_locked.get(model) == row),
            permits, modes,
        )
        result = eligible_offers(unchanged, owner, permits, modes, partial=bool(locked_rows))
        if locked_rows:
            result["lockedItems"] = locked_rows
        return result

    @router.get("/history")
    def history(request: Request):
        owner=session(request)["legacy_user_id"]
        items=jobs.history(connect,owner)
        key=request.headers.get("X-IZO-Pending")
        if key:
            with closing(connect()) as conn:
                existing=jobs.read(conn,owner,jobs.job_id(owner,key))
            if existing:
                return {"items":items,"accepted":True}
        return {"items":items}

    async def accept(client, owner, job, result):
        ident = job["id"]
        metered = job["price"]["profile"].get("operation")
        if metered and result == {"rejected":True} and not job["supplier"]:
            return jobs.checkpoint(connect, owner, ident, "failed")
        if metered in polza_tools.PATHS:
            receipt = await asyncio.to_thread(polza_tools.direct,result,job,storage())
            return jobs.checkpoint(connect, owner, ident, "completed", debit=debit, **receipt)
        supplier = transport.validate(result, job)
        if result["status"] == "failed":
            try:
                charged=transport.extract_polza_actual_cost_rub(result)
            except Exception:
                charged=None
            state="failed" if metered and charged==0 and not job.get("polzaCostRub") else "review"
            extra={"polzaCostRub":format(charged,"f")} if charged and not job.get("polzaCostRub") else {}
            return jobs.checkpoint(connect, owner, ident, state, supplier=supplier, **extra)
        current = jobs.checkpoint(connect, owner, ident, "processing", supplier=supplier,statusFailures=0)
        if result["status"] != "completed" or current["status"] != "processing":
            return current
        try:
            cost, count = transport.receipt(result, job)
        except Exception:
            return jobs.checkpoint(connect, owner, ident, "review")
        jobs.checkpoint(connect, owner, ident, "processing", polzaCostRub=cost)
        names = []
        try:
            for index in range(count):
                data = await client.download(supplier, index)
                names.append(await asyncio.to_thread(transport.save, storage(), job, index, data))
        except Exception:
            return jobs.checkpoint(connect, owner, ident, "processing", deliveryFailure=True)
        return jobs.checkpoint(connect, owner, ident, "completed", files=names, debit=debit, polzaCostRub=cost)

    @router.post("/generate")
    async def generate(request: Request, body: Command):
        trusted = session(request)
        owner = trusted["legacy_user_id"]
        ident = jobs.job_id(owner, request.headers.get("Idempotency-Key"))
        if re.search(r"[\x00-\x1f\x7f]", body.prompt+body.question):
            raise HTTPException(422, "POLZA_STUDIO_INVALID")
        command = body.model_dump()
        for field in ("uploads","question"):
            if not command[field]:
                command.pop(field)
        with closing(connect()) as conn:
            old = jobs.replay(conn, owner, ident, policy.digest(command))
            if old:
                return jobs.visible(old)
            quote = policy.available(conn, owner, economy).get(body.model)
            if quote and len(body.prompt)>quote["profile"]["limit"]:
                raise HTTPException(422, "POLZA_STUDIO_INVALID")
            if not quote:
                raise HTTPException(403, "POLZA_STUDIO_PLAN")
        try:
            await asyncio.to_thread(polza_tools.validate, body, quote["profile"])
        except Exception:
            raise HTTPException(422, "POLZA_STUDIO_FRAME" if body.frame or body.model==policy.VIDEO else "POLZA_STUDIO_INVALID") from None
        verify(trusted)
        client, permits = await gateway(request)
        if quote["kind"] == "video" and policy.independent_video():
            modes = await client.video_modes()
            if not modes["frame" if body.frame or body.uploads else "text"]:
                raise HTTPException(503, "POLZA_STUDIO_OFFLINE")
        job, fresh = await asyncio.to_thread(jobs.admit, connect, owner, ident, command, economy, debit, permits, reconcile)
        if fresh:
            try:
                result = await client.submit(job | {"frame":body.frame,"uploads":body.uploads,"question":body.question})
                job = await accept(client, owner, job, result)
            except Exception:
                # A lost acknowledgement must never trigger a second paid POST.
                job = lookup(owner, ident)
                if job["status"] == "submitting":
                    job = jobs.checkpoint(connect, owner, ident, "review")
        return jobs.visible(job)

    @router.post("/poll/{ident}")
    async def poll(request: Request, ident: str):
        owner = session(request)["legacy_user_id"]
        job = lookup(owner, ident)
        if job["status"] in ("submitting","processing"):
            with closing(connect()) as conn, conn:
                jobs.recover(conn,owner)
            job=lookup(owner,ident)
        if job["status"] == "processing" and job["supplier"]:
            client = relay(await asyncio.to_thread(get_key))
            try:
                job = await accept(client, owner, job, await client.status(job["supplier"]))
            except Exception:
                job=jobs.checkpoint(connect,owner,ident,"processing",statusFailure=True)
                if job["status"]=="processing":
                    raise HTTPException(503, "POLZA_STUDIO_RETRY_STATUS") from None
        return jobs.visible(job)

    @router.get("/file/{name}")
    def file(request: Request, name: str):
        owner = require_user(request)["legacy_user_id"]
        if not re.fullmatch(r"pzs_[a-f0-9]{40}-[01]\.(glb|wav|mp3|mp4|png|jpeg|webp)", name):
            raise HTTPException(404)
        job = lookup(owner, name.split("-")[0])
        target = storage() / name
        if name not in job["files"] or not target.is_file() or target.is_symlink():
            raise HTTPException(404)
        return FileResponse(target, filename=name, content_disposition_type="inline",
                            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    return router


def locked_offer_views(rows, permits, modes):
    """Serialize only display metadata; do not bind or expose a quote."""
    items = []
    for quote, plans, labels in rows:
        if not permits(quote):
            continue
        item = {"name": quote["name"], "kind": quote["kind"], "requiredPlans": list(plans),
                "requiredPlanLabels": labels, "availability": "plan_locked"}
        if quote["kind"] == "video":
            profile = quote["profile"]
            needs_frame = bool(profile.get("uploads")) or not profile.get("operation")
            has_frame = needs_frame or bool(profile.get("frame") and os.getenv("IZO_POLZA_STUDIO_I2V_ENABLED") == "1")
            video_modes = (["text"] if not needs_frame and (modes is None or modes["text"]) else [])
            if has_frame and (modes is None or modes["frame"]):
                video_modes.append("frame")
            if not video_modes:
                continue
            item["videoModes"] = video_modes
        items.append(item)
    return items


def eligible_offers(quotes, owner, permits, modes, *, partial=False):
    items = []
    for quote in quotes:
        if not permits(quote):
            continue
        item = policy.public(quote, owner)
        if modes is not None and quote["kind"] == "video":
            needs_frame = bool(item.get("uploads")) or not item.get("metered")
            if not modes["frame" if needs_frame else "text"]:
                continue
            if not modes["frame"]:
                item["frameAllowed"] = False
        items.append(item)
    if quotes and not items:
        if partial:
            return {"items": [], "offersUnavailable": True}
        raise HTTPException(503, "GENERATION_UNAVAILABLE", headers={"Cache-Control": "no-store"})
    return {"items": items}
