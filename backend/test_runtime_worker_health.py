"""Real lifespan and scheduler, synthetic clock and SQLite. No supplier requests."""

import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from app.api.routers.polza_admin import create_polza_admin_router
from app.services import polza_catalog_autorefresh as catalog
from app.services import polza_video_scheduler as scheduler
from app.services import runtime_health
from app.services.application_lifespan import GenerationConsumerOwner, make_application_lifespan
from app.services.generation_queue import GenerationQueueRuntime, consume_generation_queue


def run(scenario):
    asyncio.run(asyncio.wait_for(scenario(), timeout=10))


def test_queue_progress_stalled_degraded_failure_and_fresh_restart(monkeypatch):
    now = 0
    monkeypatch.setattr(runtime_health, "monotonic", lambda: now)

    async def verify():
        nonlocal now
        owner = GenerationConsumerOwner()
        queue = asyncio.Queue()
        started, release = asyncio.Event(), asyncio.Event()

        async def process(job_id, job, *_args, **_kwargs):
            started.set()
            await release.wait()
            if job_id == "crash":
                raise ValueError("private diagnostic")
            job["status"] = "failed" if job_id == "bad" else "completed"

        runtime = GenerationQueueRuntime(
            queue=queue, jobs={key: {"request": {}} for key in ("first", "bad", "crash")},
            parse_request=dict, perf_counter=lambda: now, build_worker_runtime=dict, process_job=process,
        )
        assert owner.health()["phase"] == "not_started"
        assert owner.start(lambda: consume_generation_queue(runtime))
        assert owner.health()["readiness"] == "unknown"
        await asyncio.sleep(0)
        now += 10_000
        assert owner.health()["phase"] == "idle"
        assert owner.health()["lastSuccessAgeSeconds"] is None
        assert owner.health()["queueDepth"] == 0
        await queue.put("first")
        assert owner.health()["queueDepth"] == 1
        await started.wait()
        now += 900
        assert owner.running and owner.health()["phase"] == "stalled"
        assert owner.health()["readiness"] == "unavailable"
        release.set()
        await queue.join()
        assert owner.health()["readiness"] == "healthy"
        now += 2
        await queue.put("bad")
        await queue.join()
        assert owner.health()["readiness"] == "degraded"
        assert owner.health()["lastSuccessAgeSeconds"] == 2
        assert owner.health()["lastErrorAgeSeconds"] == 0
        await queue.put("crash")
        await queue.join()
        assert owner.health()["phase"] == "failed"
        assert not owner.start(lambda: consume_generation_queue(runtime))
        assert "private diagnostic" not in repr(owner.health())
        with pytest.raises(ValueError, match="private diagnostic"):
            await owner.stop()
        assert owner.health()["phase"] == "failed"
        assert owner.start(lambda: consume_generation_queue(runtime))
        assert owner.health()["lastErrorAgeSeconds"] is None
        await owner.stop()
        assert owner.health()["phase"] == "stopped"

    run(verify)


def test_lifespan_report_is_isolated_admin_only_and_does_not_read_keys():
    path = "/api/admin/polza/health?view=workers"

    async def verify():
        primary = GenerationConsumerOwner()
        image = GenerationConsumerOwner()
        calls = []

        def require_admin(request):
            if request.headers.get("x-test") != "admin":
                raise HTTPException(403)

        def forbidden(*args):
            calls.append("unexpected")
            raise AssertionError("no secrets, DB or network")

        async def wait():
            runtime_health.observe("idle", ok=True)
            await asyncio.Future()

        async def startup():
            assert primary.start(wait)
            assert image.start(wait)
            await asyncio.sleep(0)

        app = FastAPI(lifespan=make_application_lifespan(startup, image.stop, primary))
        deps = SimpleNamespace(require_admin=require_admin, secret_get=forbidden, db=forbidden)
        app.include_router(create_polza_admin_router(deps, probe=forbidden), prefix="/api/admin")
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                assert (await client.get(path)).status_code == 403
                response = await client.get(path, headers={"x-test": "admin"})
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            workers = response.json()["workers"]
            assert set(workers) == {
                "generation-consumer", "polza-image-consumer", "polza-video-consumer", "polza-catalog-autorefresh"
            }
            assert workers["generation-consumer"]["readiness"] == "healthy"
            assert workers["polza-image-consumer"]["phase"] == "idle"
            assert workers["polza-video-consumer"]["phase"] == "not_started"
            assert set(workers["generation-consumer"]) == {
                "phase", "readiness", "queueDepth", "lastErrorAgeSeconds", "lastSuccessAgeSeconds"
            }
            assert runtime_health.worker_report(FastAPI())["workers"]["generation-consumer"]["phase"] == "not_started"
        assert not calls and not primary.running and not image.running

    run(verify)


def test_catalog_retry_wait_and_progress_survive_graceful_stop(monkeypatch):
    now = 10
    monkeypatch.setattr(runtime_health, "monotonic", lambda: now)

    async def verify():
        nonlocal now
        owner = GenerationConsumerOwner("polza-catalog-autorefresh")
        delays = asyncio.Queue()
        advance = asyncio.Event()
        states = iter(["retry", "refreshed"])

        async def refresh(_):
            return next(states)

        async def sleep(delay):
            await delays.put(delay)
            await advance.wait()
            advance.clear()

        monkeypatch.setattr(catalog, "refresh_if_due", refresh)
        assert owner.start(lambda: catalog.run(None, sleep=sleep))
        assert await delays.get() == catalog.RETRY_SECONDS
        now += catalog.RETRY_SECONDS
        assert owner.health()["readiness"] == "degraded"
        advance.set()
        assert await delays.get() == catalog.NORMAL_CHECK_SECONDS
        assert owner.health()["readiness"] == "healthy"
        assert owner.health()["lastErrorAgeSeconds"] == catalog.RETRY_SECONDS
        now += catalog.NORMAL_CHECK_SECONDS + 45
        assert owner.health()["phase"] == "stalled"
        await owner.stop()
        assert owner.health()["phase"] == "stopped"

    run(verify)


@pytest.mark.parametrize("attempt", range(3))
def test_interrupted_video_lease_recovers_once_after_expiry(tmp_path, attempt, monkeypatch):
    instant = datetime(2026, 12, 1, tzinfo=timezone.utc)
    job = "video_" + format(attempt + 1, "032x")
    elapsed = 0
    monkeypatch.setattr(runtime_health, "monotonic", lambda: elapsed)

    def connect():
        return sqlite3.connect(tmp_path / "synthetic.sqlite")

    with closing(connect()) as conn, conn:
        conn.executescript("""
            CREATE TABLE jobs(id TEXT PRIMARY KEY,user_id TEXT,provider TEXT,mode TEXT,status TEXT,
                              settings_json TEXT,created_at TEXT);
            CREATE TABLE generation_admissions(job_id TEXT,user_id TEXT);
        """)
        conn.execute("INSERT INTO jobs VALUES (?, 'owner', 'polza', 'text_to_video', 'queued', ?, ?)",
                     (job, json.dumps({"polzaVideoAdmission": {}}), instant.isoformat()))
        conn.execute("INSERT INTO generation_admissions VALUES (?, 'owner')", (job,))

    async def verify():
        nonlocal elapsed
        owner = GenerationConsumerOwner("polza-video-consumer")
        claimed = asyncio.Event()
        draining = asyncio.Event()
        release = asyncio.Event()

        async def blocked(*_):
            claimed.set()
            try:
                await asyncio.Future()
            finally:
                draining.set()
                await release.wait()

        def consumer():
            return scheduler.run_worker(connect, blocked, allow_job=lambda *_: True, clock=lambda: instant)

        assert owner.start(consumer)
        await claimed.wait()
        elapsed = 70
        assert owner.health()["phase"] == "stalled"
        stop = asyncio.create_task(owner.stop())
        await draining.wait()
        assert owner.health()["phase"] == "draining"
        with pytest.raises(RuntimeError, match="stopping"):
            owner.start(consumer)
        release.set()
        await stop
        assert owner.health()["phase"] == "stopped"

    run(verify)

    def claim(seconds):
        return scheduler.claim_due(connect, now=instant + timedelta(seconds=seconds), allow_job=lambda *_: True)

    assert claim(69) is None
    recovered = claim(70)
    assert recovered.job == job and claim(70) is None
    assert scheduler.finish(connect, recovered, state="unknown_hold", now=instant + scheduler.LEASE)
    assert claim(100_000) is None


def test_idle_video_polls_cannot_mask_delivery_errors_or_expired_readiness(monkeypatch):
    from app.services import polza_video_runtime as video

    async def verify():
        owner = GenerationConsumerOwner("polza-video-consumer")
        app = FastAPI()
        app.state.runtime_worker_owners = {"polza-video-consumer": owner}
        paused, wake = asyncio.Event(), asyncio.Event()
        claim = SimpleNamespace(owner="owner", job="job")
        items = iter((claim, None, claim, claim))
        states = iter(("awaiting_artifact", "awaiting_provider", "completed"))
        monkeypatch.setattr(scheduler, "claim_due", lambda *args, **kwargs: next(items))
        monkeypatch.setattr(scheduler, "finish", lambda *a, state, **kw: state != "completed")

        async def pause(_):
            paused.set()
            await wake.wait()
            wake.clear()

        async def advance(*_):
            return next(states)

        monkeypatch.setattr(video, "admin_runtime_state", lambda: "ready")
        assert owner.start(lambda: scheduler.run_worker(None, advance, allow_job=lambda *_: True, pause=pause))
        try:
            for _ in range(3):
                await paused.wait()
                assert owner.health()["readiness"] == "degraded"
                assert owner.health()["lastSuccessAgeSeconds"] is None
                paused.clear()
                wake.set()
            await paused.wait()
            assert owner.health()["readiness"] == "healthy"
            monkeypatch.setattr(video, "admin_runtime_state", lambda: "relay_not_ready")
            status = runtime_health.worker_report(app)["workers"]["polza-video-consumer"]
            assert status["readiness"] == "degraded" and status["localRelay"] == "relay_not_ready"
        finally:
            await owner.stop()

    run(verify)


def test_image_retries_preserve_errors_until_a_completed_result():
    async def verify():
        owner = GenerationConsumerOwner("polza-image-consumer")
        queue = asyncio.Queue()
        job = {"request": {}}
        states = iter(("awaiting_provider", "awaiting_artifact", "awaiting_provider", "ready"))

        async def process(ident, data, *args, **kwargs):
            state = next(states)
            data.update(polzaStatus=state, status="completed" if state == "ready" else "running")

        runtime = GenerationQueueRuntime(
            queue=queue, jobs={"image": job}, parse_request=dict, perf_counter=lambda: 0,
            build_worker_runtime=dict, process_job=process,
        )
        assert owner.start(lambda: consume_generation_queue(runtime))
        try:
            for expected in ("unknown", "degraded", "degraded", "healthy"):
                await queue.put("image")
                await queue.join()
                assert owner.health()["readiness"] == expected
                if expected != "healthy":
                    assert owner.health()["lastSuccessAgeSeconds"] is None
        finally:
            await owner.stop()

    run(verify)
