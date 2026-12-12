from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

import main
from app.services.ltx_video import (
    LocalLtxRequestError, resolve_local_ltx_profile, submit_local_ltx_job,
)
from app.services.ltx_video import public_readiness as proof
from test_support.video_generation import video_api


Q3 = "local/ltx-2.3-fast-q3"
Q4 = "local/ltx-2.3-standard-q4"
PAYLOAD = {"model": Q3, "mode": "text_to_video", "prompt": "Synthetic smoke",
           "duration": 2, "resolution": "480p", "aspectRatio": "16:9"}


class FakeWorker:
    base_url = "http://fixed-video-service.invalid"

    def __init__(self):
        self.calls = []
        self.ready = True
        self.available = {Q3}
        self.submissions = []

    async def readiness(self, *, strict=False):
        assert strict
        self.calls.append("gpu")
        await asyncio.sleep(0)
        return {"ready": self.ready}

    async def check_workflow_requirements(self, *, profile, workflow_path):
        self.calls.append(profile.model_id)
        return {"ok": profile.model_id in self.available}

    async def submit(self, prompt, *, client_id):
        self.submissions.append(client_id)
        await asyncio.sleep(0)
        return "synthetic-" + client_id


def balance_and_jobs():
    with main.db() as conn:
        return (conn.execute("SELECT token_balance FROM users WHERE id='video-user'").fetchone()[0],
                conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])


@pytest.fixture
def local(video_api, monkeypatch, tmp_path):
    with main.db() as conn:
        conn.execute("UPDATE users SET role='user',plan='free' WHERE id='video-user'")
    path = tmp_path / "authorized-ltx-workflow.json"
    path.write_text("fixture, private worker only", encoding="utf-8")
    worker = FakeWorker()
    settings = {"videoEnabled": True, "videoProfile": Q3}
    previous = main._saved_setting

    async def optional_catalogue(*args, **kwargs):
        return [], False

    async def unexpected_upstream(*args, **kwargs):
        pytest.fail("A failed local selection used OpenRouter as fallback")

    monkeypatch.setattr(main, "LOCAL_LTX_ENABLED", True)
    monkeypatch.setattr(main, "LOCAL_LTX_WORKFLOW_API_PATH", path)
    monkeypatch.setattr(main.ltx_video, "ComfyLtxClient", lambda *a, **k: worker)
    monkeypatch.setattr(main, "_saved_setting", lambda key: settings if key == "config_ui_runtime" else previous(key))
    monkeypatch.setattr(main, "read_openrouter_picker_snapshot", optional_catalogue)
    monkeypatch.setattr(main, "fetch_openrouter_video_catalog", unexpected_upstream)
    monkeypatch.setattr(proof, "_CACHE", proof.LocalReadinessCache())
    return video_api, worker, settings


def local_picker_ids(api):
    response = api.get("/api/video/config")
    assert response.status_code == 200 and response.json()["plan"] == "free"
    return {row["id"] for row in response.json()["modes"]["text_to_video"]}


def assert_no_local_admission(api):
    before = balance_and_jobs()
    for path in ("/api/video/estimate", "/api/video/generate"):
        r = api.post(path, json=PAYLOAD)
        assert r.status_code == 503, r.text
        assert "Локальн" in r.json()["detail"], r.text
    assert balance_and_jobs() == before


def test_missing_profile_is_hidden_and_not_quoted_or_debited(local):
    api, worker, settings = local
    settings["videoProfile"] = Q4
    assert Q3 not in local_picker_ids(api)  # Existing stable public id, now backed by Q4
    assert_no_local_admission(api)
    assert Q4 in worker.calls and not worker.submissions


@pytest.mark.parametrize("switch", ["settings", "server"])
def test_each_flag_disables_all_local_operations_without_a_probe(local, monkeypatch, switch):
    api, worker, settings = local
    if switch == "server":
        monkeypatch.setattr(main, "LOCAL_LTX_ENABLED", False)
    else:
        settings["videoEnabled"] = False
    assert Q3 not in local_picker_ids(api)
    assert_no_local_admission(api)
    assert not worker.calls and not worker.submissions


def test_stale_positive_never_admits_a_new_generation(local):
    api, worker, _settings = local
    assert Q3 in local_picker_ids(api)
    quote = api.post("/api/video/estimate", json=PAYLOAD)
    assert quote.status_code == 200 and quote.json()["chargedTokens"] == 1
    assert worker.calls == ["gpu", Q3]
    worker.available.clear()
    before = balance_and_jobs()
    result = api.post("/api/video/generate", json=PAYLOAD)
    assert result.status_code == 503 and "Локальн" in result.json()["detail"], result.text
    assert balance_and_jobs() == before and not worker.submissions
    assert worker.calls == ["gpu", Q3, "gpu", Q3]


def test_short_cache_coalesces_recovers_and_never_uses_another_profile(tmp_path, monkeypatch):
    worker, cache = FakeWorker(), proof.LocalReadinessCache()
    source = tmp_path / "workflow.json"
    source.write_text("fixture", encoding="utf-8")
    now = [0.0]
    monkeypatch.setattr(proof, "time", SimpleNamespace(monotonic=lambda: now[0]))

    async def check(profile):
        return (await proof.local_public_readiness(
            client=worker, workflow_path=source, profile=resolve_local_ltx_profile(profile),
            flags_enabled=True, cache=cache,
        ))[0]

    async def scenario():
        assert await asyncio.gather(check(Q3), check(Q3), check(Q3)) == [True] * 3
        assert worker.calls == ["gpu", Q3]
        assert not await check(Q4)
        worker.available.add(Q4)
        assert not await check(Q4)
        now[0] = 3.1
        assert await check(Q4)
        worker.available.remove(Q3)
        now[0] = 10.1
        assert not await check(Q3)
        assert not cache.flights

    asyncio.run(scenario())


def test_timed_out_proof_never_claims_ready_and_cleans_flight(tmp_path):
    worker, cache = FakeWorker(), proof.LocalReadinessCache()
    source = tmp_path / "workflow.json"
    source.write_text("fixture", encoding="utf-8")
    async def stalled(**_kwargs):
        await asyncio.sleep(10)
    worker.readiness = stalled

    async def scenario():
        ready, reason = await proof.local_public_readiness(
            client=worker, workflow_path=source, profile=resolve_local_ltx_profile(Q3),
            flags_enabled=True, cache=cache, timeout_seconds=0.02,
        )
        assert (ready, reason) == (False, "unavailable") and not cache.flights

    asyncio.run(asyncio.wait_for(scenario(), 1))


def test_cancelled_owner_releases_followers_without_a_background_probe(tmp_path):
    worker, cache = FakeWorker(), proof.LocalReadinessCache()
    source = tmp_path / "workflow.json"
    source.write_text("fixture", encoding="utf-8")
    original = worker.readiness

    async def scenario():
        started = asyncio.Event()
        async def stalled(**_kwargs):
            started.set()
            await asyncio.sleep(10)

        async def check():
            return await proof.local_public_readiness(
                client=worker, workflow_path=source, profile=resolve_local_ltx_profile(Q3),
                flags_enabled=True, cache=cache,
            )

        worker.readiness = stalled
        owner = asyncio.create_task(check())
        await started.wait()
        follower = asyncio.create_task(check())
        await asyncio.sleep(0)
        owner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await owner
        assert await follower == (False, "unavailable")
        assert not cache.flights
        worker.readiness = original
        assert await check() == (True, "")

    asyncio.run(asyncio.wait_for(scenario(), 1))


def test_transaction_allows_only_one_submit_after_parallel_preflight(video_api):
    # Both requests have already passed the async ready check. The DB owns the
    # last slot test, so the second request cannot debit even on simultaneous arrival.
    worker = FakeWorker()
    profile = resolve_local_ltx_profile(Q3)
    source = Path(__file__).parent / "workflows" / "ltx23_t2v_api.json"
    req = SimpleNamespace(model=Q3, mode="text_to_video", prompt="fixture", duration=2,
                          resolution="480p", aspectRatio="16:9", generateAudio=False)
    charges = []
    refunds = []

    def charge(conn, user, cost, job_id, *_args):
        conn.execute("UPDATE users SET token_balance=token_balance-? WHERE id=?", (cost, user))
        charges.append(job_id)
        return {"new_balance": conn.execute("SELECT token_balance FROM users WHERE id=?", (user,)).fetchone()[0]}

    async def parallel():
        async def submit():
            return await submit_local_ltx_job(
                req, user_id="video-user", profile=profile, workflow_path=source, client=worker,
                open_db=main.db, reserve_storage=lambda *a: None, charge_tokens=charge,
                refund_tokens=lambda *a, **k: refunds.append(a),
            )
        return await asyncio.gather(submit(), submit(), return_exceptions=True)

    before = balance_and_jobs()
    outcomes = asyncio.run(parallel())
    assert len(charges) == len(worker.submissions) == 1 and not refunds
    assert sum(isinstance(outcome, dict) for outcome in outcomes) == 1
    assert any(isinstance(outcome, LocalLtxRequestError) and outcome.status_code == 409 for outcome in outcomes)
    assert balance_and_jobs() == (before[0] - 1, before[1] + 1)
