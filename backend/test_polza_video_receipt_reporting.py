"""Settled Polza video cost through trusted-admin endpoints; no provider I/O."""
from asyncio import run
from decimal import Decimal
import json
from uuid import uuid4

from fastapi.testclient import TestClient

import main
from app.integrations.polza_video_uds import VerifiedArtifact
from app.integrations.polza_video_wire import VideoStatus
from app.services.polza_video_admission import MARKER, claim_submit, remember_supplier_id
from app.services.polza_video_offer import ExactVideoQuote, SMOKE_SUPPLIER_CAP_RUB
from app.services.polza_video_receipt_reporting import verified_native_video_observations, verified_video_costs
from app.services.polza_video_settlement import NATIVE, RECEIPT, _read, _settle, tick
from app.services.polza_video_studio import MODEL, Request, Sale, Studio
from test_admin_analytics import bearer, make_admin, register, temp_db
from test_polza_image_receipt_reporting import _seed as seed_image
from test_polza_video_native_receipt_observation import Media


def _settled(owner, supplier_id, folder, amount="1.62000001"):
    sale = Sale(ExactVideoQuote(Decimal("2"), SMOKE_SUPPLIER_CAP_RUB, "a"*64), Decimal("5"), 7)
    studio = Studio(main.db, lambda *_: sale, lambda *_: None, main.charge_generation_tokens)
    job = studio.submit(owner, Request("blue ocean"), key=f"pzv-{uuid4()}",
                        quote_id=sale.public()["fingerprint"])["id"]
    with main.db() as conn:
        saved = _read(conn, owner, job)
    permit = claim_submit(main.db, saved.owned)
    assert remember_supplier_id(main.db, saved.owned, grant=permit.grant, supplier_id=supplier_id)
    assert _settle(main.db, saved, supplier_id, Decimal(amount),
                   folder / (job+".mp4"), VerifiedArtifact(100, "b"*64), lambda *_: None) == "completed"
    return job


def _ledger(conn, job):
    return conn.execute(
        "SELECT id,meta_json FROM token_ledger WHERE json_extract(meta_json,'$.jobId')=? AND delta<0",
        (job,),
    ).fetchone()


def _snapshot(conn):
    return [list(map(tuple, conn.execute(f"SELECT * FROM {table} ORDER BY 1")))
            for table in ("users", "token_ledger", "generation_admissions", "generation_refunds", "jobs", "videos", "payments", "refunds")]


def test_admin_video_supplier_receipts_use_settlement_and_preserve_every_charge(temp_db, tmp_path):
    headers = bearer(make_admin())
    with TestClient(main.app) as client:
        for local in ("video", "foreign"):
            register(client, f"{local}-receipts@example.com")
        with main.db() as conn:
            identity = "SELECT internal_user_id,legacy_user_id FROM auth_identities WHERE provider_user_id=?"
            iuid, owner = conn.execute(identity, ("video-receipts@example.com",)).fetchone()
            foreign_id, foreign = conn.execute(identity, ("foreign-receipts@example.com",)).fetchone()
            conn.execute("UPDATE users SET plan='business',token_balance=500 WHERE id IN (?,?)", (owner, foreign))
        valid = _settled(owner, "gen_88000001", tmp_path)
        cross_video = _settled(owner, "gen_88000002", tmp_path)
        cross_image = _settled(owner, "gen_88000003", tmp_path)
        _settled(foreign, "gen_88000002", tmp_path)
        corrupt = {kind: _settled(owner, "gen_880000"+str(index), tmp_path)
                   for index, kind in enumerate(("hash", "bytes", "timestamp", "mismatch", "unsettled", "other-owner",
                                                 "multi-debit", "missing", "no-id", "over-quote", "zero"), start=10)}
        with main.db() as conn:
            seed_image(conn, owner, "image-other", "gen_88000003", amount="3")
            for kind, job in corrupt.items():
                ledger_id, raw = _ledger(conn, job)
                meta = json.loads(raw)
                proof = meta[RECEIPT]
                if kind == "hash":
                    proof["artifact_sha256"] = "bad"
                elif kind == "bytes":
                    proof["artifact_bytes"] = True
                elif kind == "timestamp":
                    proof["recorded_at"] = "2026-01-01T10:00:00+00:00"
                elif kind == "mismatch":
                    meta[MARKER]["request_fingerprint"] = "c"*64
                    conn.execute("UPDATE generation_admissions SET request_fingerprint=? WHERE job_id=?", ("c"*64, job))
                elif kind == "unsettled":
                    conn.execute("UPDATE jobs SET status='failed' WHERE id=?", (job,))
                elif kind == "other-owner":
                    conn.execute("UPDATE token_ledger SET user_id=? WHERE id=?", (foreign, ledger_id))
                elif kind == "multi-debit":
                    conn.execute("INSERT INTO token_ledger (id,user_id,delta,reason,meta_json,created_at) "
                                 "SELECT 'second-debit',user_id,delta,reason,meta_json,created_at FROM token_ledger WHERE id=?",
                                 (ledger_id,))
                elif kind == "missing":
                    del meta[RECEIPT]
                elif kind == "no-id":
                    del meta[MARKER]["supplier_id"]
                elif kind == "over-quote":
                    proof["cost_rub"] = "2.00000001"
                elif kind == "zero":
                    proof["cost_rub"] = "0"
                conn.execute("UPDATE token_ledger SET meta_json=? WHERE id=?", (json.dumps(meta), ledger_id))
            before = _snapshot(conn)
            trace = []
            conn.set_trace_callback(trace.append)
            assert verified_video_costs(conn, owner, displayed_job_ids=[]) == {} and not trace
            assert verified_video_costs(conn, owner, displayed_job_ids=[corrupt["hash"]]) == {} and len(trace) == 1
            assert verified_video_costs(conn, owner, displayed_job_ids=[valid]) == {valid: Decimal("1.62000001")}
            assert len(trace) == 3 and "gen_88000001" in trace[-1] and "gen_88000002" not in trace[-1]
        endpoint = f"/api/admin/users/{iuid}"
        summary = client.get(endpoint+"/analytics-v2", headers=headers)
        history = client.get(endpoint+"/history-v2?section=generations", headers=headers)
        foreign_summary = client.get(f"/api/admin/users/{foreign_id}/analytics-v2", headers=headers)
        assert summary.status_code == history.status_code == foreign_summary.status_code == 200
        economics = summary.json()["generation_economics"]
        assert economics["polza_video_supplier_cost_rub"] == "1.62000001"
        assert economics["polza_video_supplier_receipt_count"] == 1
        assert economics["polza_image_supplier_cost_rub"] == "3" and economics["actual_api_cost_rub"] == 0
        assert foreign_summary.json()["generation_economics"]["polza_video_supplier_cost_rub"] is None
        assert summary.json()["cash_economics"]["net_received_rub"] == 0
        rows = {r["job_id"]: r for r in history.json()["items"]}
        assert rows[valid]["polza_video_supplier_cost_rub"] == "1.62000001"
        assert rows[valid]["tokens"]["net"] == 7
        assert all(rows[job]["polza_video_supplier_cost_rub"] is None for job in (*corrupt.values(), cross_video, cross_image))
        assert rows["image-other"]["polza_image_supplier_cost_rub"] == "3"
        assert "polza_video_supplier_cost_rub" not in rows["image-other"]
        assert "gen_88000001" not in summary.text + history.text and "artifact_sha256" not in history.text
        with main.db() as conn:
            assert _snapshot(conn) == before


def _native_observed(owner, supplier_id, job_dir, cost="1.62"):
    """Dispatch and observe a native cost, but never settle or deliver."""
    from app.integrations.polza_video_wire import MediaContractError

    sale = Sale(ExactVideoQuote(Decimal("2"), SMOKE_SUPPLIER_CAP_RUB, "a"*64), Decimal("5"), 7)
    studio = Studio(main.db, lambda *_: sale, lambda *_: None, main.charge_generation_tokens)
    job = studio.submit(owner, Request("blue ocean"), key=f"pzv-{uuid4()}",
                        quote_id=sale.public()["fingerprint"])["id"]
    status = VideoStatus(supplier_id, "completed", Decimal(cost), "https://s3.polza.ai/f/fixture/out.mp4")
    media = Media(status, store_error=MediaContractError("VIDEO_ARTIFACT_UNAVAILABLE"))

    async def submit(prompt, *, cap):
        assert cap == Decimal("2")
        return status

    media.submit = submit  # first dispatch is granted by the tick itself
    result = run(tick(main.db, owner, job, media=media, directory=job_dir, evict=lambda *_: None))
    assert result == ("receipt_review" if Decimal(cost) > 2 else "awaiting_artifact")
    return job


def _tamper(job, mutate):
    with main.db() as conn:
        ledger_id, raw = _ledger(conn, job)
        meta = json.loads(raw)
        mutate(meta)
        conn.execute("UPDATE token_ledger SET meta_json=? WHERE id=?", (json.dumps(meta), ledger_id))


def test_native_observation_is_separate_final_receipt_wins_and_no_ids_leak(temp_db, tmp_path):
    headers = bearer(make_admin())
    with TestClient(main.app) as client:
        register(client, "native-receipts@example.com")
        register(client, "foreign-native@example.com")
        with main.db() as conn:
            identity = "SELECT internal_user_id,legacy_user_id FROM auth_identities WHERE provider_user_id=?"
            iuid, owner = conn.execute(identity, ("native-receipts@example.com",)).fetchone()
            foreign_iuid, foreign = conn.execute(identity, ("foreign-native@example.com",)).fetchone()
            conn.execute("UPDATE users SET plan='business',token_balance=500 WHERE id IN (?,?)", (owner, foreign))
        held = _native_observed(owner, "gen_89000006", tmp_path)
        over = _native_observed(owner, "gen_89000013", tmp_path, "2.50")
        settled = _settled(owner, "gen_89000007", tmp_path, "1.62")
        foreign_held = _native_observed(foreign, "gen_89000012", tmp_path)
        # Fail-closed evidence, corrupted after a valid observation:
        #   malformed amount, wrong model, missing observation, foreign debit.
        malformed = _native_observed(owner, "gen_89000008", tmp_path)
        _tamper(malformed, lambda meta: meta[NATIVE].update(cost_rub="1.000000001"))
        wrong_model = _native_observed(owner, "gen_89000009", tmp_path)
        _tamper(wrong_model, lambda meta: meta["billing"].update(model_id="polza:other-model"))
        no_observation = _native_observed(owner, "gen_89000010", tmp_path)
        _tamper(no_observation, lambda meta: meta.pop(NATIVE))
        stolen = _native_observed(owner, "gen_89000011", tmp_path)
        with main.db() as conn:
            ledger_id, _ = _ledger(conn, stolen)
            conn.execute("UPDATE token_ledger SET user_id=? WHERE id=?", (foreign, ledger_id))
        before = None
        with main.db() as conn:
            conn.execute("UPDATE jobs SET status=? WHERE id=?", ("failed", held))
            before = _snapshot(conn)
            trace = []
            conn.set_trace_callback(trace.append)
            assert verified_native_video_observations(conn, owner) == {held: Decimal("1.62"), over: Decimal("2.50")}
            assert verified_native_video_observations(conn, foreign) == {foreign_held: Decimal("1.62")}
            assert len(trace) == 4  # two bounded reads per owner call, nothing else
            assert verified_native_video_observations(conn, owner, displayed_job_ids=[over]) == {over: Decimal("2.50")}
            assert not verified_native_video_observations(conn, owner, displayed_job_ids=[settled, foreign_held])
            # Read-only: the reporting path never mutates rows.
            assert _snapshot(conn) == before
        summary = client.get(f"/api/admin/users/{iuid}/analytics-v2", headers=headers)
        history = client.get(f"/api/admin/users/{iuid}/history-v2?section=generations", headers=headers)
        foreign_summary = client.get(f"/api/admin/users/{foreign_iuid}/analytics-v2", headers=headers)
        assert summary.status_code == history.status_code == foreign_summary.status_code == 200
        economics = summary.json()["generation_economics"]
        # Final receipt stays the only counted/settled amount; native is separate.
        assert economics["polza_video_supplier_cost_rub"] == "1.62"
        assert economics["polza_video_supplier_receipt_count"] == 1
        assert economics["polza_video_native_unsettled_count"] == 2
        assert Decimal(economics["polza_video_native_unsettled_cost_rub"]) == Decimal("4.12")
        # Foreign owner sees only their own valid native observation.
        foreign_economics = foreign_summary.json()["generation_economics"]
        assert foreign_economics["polza_video_supplier_cost_rub"] is None
        assert foreign_economics["polza_video_native_unsettled_count"] == 1
        rows = {r["job_id"]: r for r in history.json()["items"]}
        assert rows[settled]["polza_video_supplier_cost_rub"] == "1.62"
        assert rows[settled]["polza_video_native_unsettled_cost_rub"] is None
        assert rows[settled]["polza_video_native_state"] is None
        assert rows[held]["polza_video_supplier_cost_rub"] is None
        assert rows[held]["polza_video_native_unsettled_cost_rub"] == "1.62"
        assert rows[held]["polza_video_native_state"] == "observed_native_not_delivered"
        assert rows[over]["polza_video_supplier_cost_rub"] is None
        assert rows[over]["polza_video_native_unsettled_cost_rub"] == "2.5"
        for rejected in (malformed, wrong_model, no_observation, stolen):
            assert rows[rejected]["polza_video_native_unsettled_cost_rub"] is None
            assert rows[rejected]["polza_video_native_state"] is None
        # No provider/generation external IDs, raw metadata or artifact data leak.
        assert "gen_89000006" not in summary.text + history.text
        assert "gen_89000007" not in summary.text + history.text
        assert "observed_at" not in summary.text + history.text
        assert "supplier_id" not in summary.text + history.text
        assert "artifact_sha256" not in summary.text + history.text
        assert "request_fingerprint" not in summary.text + history.text
