"""Bounded local workload. No lifespan, live secrets, external transports or charges."""
import asyncio
from collections import Counter
from contextlib import closing
from dataclasses import replace
import json
from time import perf_counter_ns

import httpx
import pytest

import main
from app.services.generation_queue import consume_generation_queue
from app.services.polza_image_artifact import PolzaImageFiles
from app.services.polza_image_runtime import Outcome
from tools.performance_baseline import MARKER, POLICY, backend_receipt

OWNER = "perf-owner"
OTHER = "perf-other"
STAMP = "2026-01-01T00:00:00+00:00"


async def ready(client):
    response = await client.get("/api/health")
    assert response.status_code == 200 and response.json()["ready"] is True


async def bootstrap(client):
    # The storage/readiness portion of startup. Never start the live service owners.
    started = perf_counter_ns()
    main.db_guard_preflight()
    main.init_db()
    main.enforce_db_guard_after_migrations()
    await ready(client)
    elapsed = perf_counter_ns() - started
    started = perf_counter_ns()
    for _ in range(8):
        await ready(client)
    return elapsed, (perf_counter_ns() - started) // 8


def gallery_workload(db):
    with db:
        db.executemany(
            "INSERT INTO users (id,plan,created_at,last_login_at) VALUES (?,'mini',?,?)",
            [(user, STAMP, STAMP) for user in (OWNER, OTHER)],
        )
        db.executemany(
            "INSERT INTO images (id,user_id,url,thumbnail_url,width,height,mode,provider,created_at) "
            "VALUES (?,?,'/media/local.png','/media/local-thumb.png',256,256,'text_to_image','fixture',?)",
            [(f"fixture_{i}", OWNER if i < 48 else OTHER, STAMP) for i in range(64)],
        )
    started = perf_counter_ns()
    counts = [main.storage_count_active_gallery_images(db, user) for user in (OWNER, OTHER) * 32]
    duration = perf_counter_ns() - started
    assert counts == [48, 16] * 32
    return duration // len(counts)


class FiniteQueue(asyncio.Queue):
    """Stop the real single-consumer loop when all jobs and retries have drained."""
    completed = 0

    async def get(self):
        return self.get_nowait()

    def task_done(self):
        super().task_done()
        self.completed += 1


async def worker_workload(db):
    queue = FiniteQueue()
    polls = Counter()
    saved = Counter()
    jobs = {}
    with db:
        for i in range(8):
            job_id = f"job_perf_{i}"
            job = {
                "id": job_id, "userId": OWNER, "status": "queued", "createdAt": STAMP,
                "request": {"mode": "text_to_image", "provider": "polza", "prompt": "synthetic"},
            }
            main.persist_job(job, conn=db)
            jobs[job_id] = job
            queue.put_nowait(job_id)

    async def advance(job_id, user_id, prompt):
        assert user_id == OWNER and prompt == "synthetic"
        polls[job_id] += 1
        if polls[job_id] == 1:
            return Outcome("awaiting_provider")
        files = PolzaImageFiles(main.MEDIA / "local.png", main.MEDIA / "thumb.png", 256, 256)
        return Outcome("ready", files=files)

    async def save(record, job_id, user_id, request, created):
        saved[job_id] += 1
        main.persist_image(record, job_id)

    def unexpected(*args, **kwargs):
        pytest.fail("unexpected provider, billing or fallback operation")

    def runtime():
        return replace(
            main._generation_worker_runtime(),
            advance_polza_image=advance, requeue_polza_image=queue.put_nowait,
            send_to_comfyui=unexpected, send_to_openrouter=unexpected,
            settle_openrouter=unexpected, refund_tokens=unexpected, mock_image=unexpected,
            gallery_quota=lambda user_id: {"gallery_full": False},
            public_url=lambda path, user_id: f"/media/{path.name}",
            save_image=save, now_iso=lambda: STAMP,
        )

    consumer = replace(main._generation_queue_runtime(queue), jobs=jobs, build_worker_runtime=runtime)
    started = perf_counter_ns()
    with pytest.raises(asyncio.QueueEmpty):
        await consume_generation_queue(consumer)
    duration = perf_counter_ns() - started
    assert queue.empty() and queue.completed == 2 * len(jobs)
    assert polls == {job_id: 2 for job_id in jobs}
    assert saved == {job_id: 1 for job_id in jobs}
    rows = db.execute(
        "SELECT j.id FROM jobs j JOIN images i ON i.id=j.result_image_id AND i.job_id=j.id "
        "WHERE j.user_id=? AND i.user_id=? AND j.status='completed' AND j.progress=100",
        (OWNER, OWNER),
    ).fetchall()
    assert sorted(row["id"] for row in rows) == sorted(jobs)
    assert main.storage_count_active_gallery_images(db, OWNER) == 48 + len(jobs)
    return duration


async def run_iteration():
    started = perf_counter_ns()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://testserver", trust_env=False,
    ) as client:
        bootstrap_ns, health_ns = await bootstrap(client)
    with closing(main.db()) as db:
        gallery_ns = gallery_workload(db)
        backlog_ns = await worker_workload(db)
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
    return {
        "bootstrap_ns": bootstrap_ns,
        "health_ns": health_ns,
        "gallery_ns": gallery_ns,
        "backlog_ns": backlog_ns,
        "sqlite_bytes": pages * page_size,
        "test_phase_ns": perf_counter_ns() - started,
    }


def test_performance_local_receipt(tmp_path, monkeypatch, capsys):
    assert not main.is_production_like_env()
    assert main.DB_PATH.is_relative_to(tmp_path) and main.MEDIA.is_relative_to(tmp_path)
    monkeypatch.delenv("IZO_PREPROD_PRESERVE_HISTORY", raising=False)
    spec = POLICY["suites"]["backend"]
    samples = {key: [] for key in spec["metrics"]}
    for index in range(spec["warmup"] + spec["samples"]):
        path = tmp_path / f"performance-{index}.sqlite3"
        assert not path.exists()
        monkeypatch.setattr(main, "DB_PATH", path)
        monkeypatch.setattr(main, "DB_GUARD_STATUS", {})
        result = asyncio.run(run_iteration())
        if index >= spec["warmup"]:
            for key, value in result.items():
                samples[key].append(value)
    receipt = backend_receipt(samples)
    with capsys.disabled():
        print("\n" + MARKER + json.dumps(receipt, sort_keys=True), flush=True)
