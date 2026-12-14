"""Receipt analytics through the trusted-admin API with isolated SQLite."""
from datetime import datetime, timezone
from decimal import Decimal
import json

from fastapi.testclient import TestClient

import main
from app.services.polza_image_receipt_reporting import verified_image_costs
from test_admin_analytics import bearer, make_admin, register, temp_db


def _seed(conn, owner, job, supplier, *, amount="3.00000001", state="completed",
          mode="text_to_image", foreign=None, mismatch=False, duplicate=False, quote="4", app_state=None):
    now = datetime.now(timezone.utc).isoformat()
    fingerprint = "a" * 64
    conn.execute(
        "INSERT INTO jobs (id,user_id,mode,provider,status,progress,prompt_original,settings_json,created_at) "
        "VALUES (?,?,?,?,?,100,'receipt fixture',?,?)",
        (job, owner, mode, "polza", app_state or state, '{"polzaCostRub":"999.99"}', now),
    )
    conn.execute(
        "INSERT INTO generation_admissions VALUES (?,?,?,?,?,?)",
        (owner, job, fingerprint, job, "{}", now),
    )
    metadata = {
        "provider": "polza", "jobId": job, "balance_part": 7, "daily_part": 0,
        "billing": {
            "provider": "polza", "model_id": "polza:bytedance/seedream-4",
            "currency": "RUB", "unit": "image", "quote_rub": quote,
        },
    }
    debit = "INSERT INTO token_ledger (id,user_id,delta,reason,meta_json,created_at) VALUES (?,?,-7,'generation',?,?)"
    if duplicate:
        conn.execute(debit, (job + "-duplicate", owner, json.dumps(metadata), now))
    metadata["polzaImageDispatchV1"] = {
        "fingerprint": ("b" * 64 if mismatch else fingerprint), "token": "c" * 32,
        "supplier_id": supplier, "state": state, "actual_rub": amount,
    }
    conn.execute(debit, (job + "-debit", foreign or owner, json.dumps(metadata), now))


def _snapshot(conn):
    return [list(map(tuple, conn.execute(f"SELECT * FROM {table} ORDER BY 1")))
            for table in ("token_ledger", "generation_refunds", "jobs", "payments", "refunds")]


def test_admin_polza_image_receipts_are_exact_and_read_only(temp_db):
    token = make_admin()
    headers = bearer(token)
    with TestClient(main.app) as client:
        register(client, "polza-analytics@example.com")
        register(client, "foreign-analytics@example.com")
        with main.db() as conn:
            identity = """SELECT internal_user_id,legacy_user_id FROM auth_identities WHERE provider_user_id=?"""
            iuid, owner = conn.execute(identity, ("polza-analytics@example.com",)).fetchone()
            _, foreign = conn.execute(identity, ("foreign-analytics@example.com",)).fetchone()
            for job, supplier, kwargs in [
                ("ok", "aig_ok", {}),
                ("spent-failure", "aig_failed", {"amount": "0.01", "state": "failed"}),
                ("zero", "aig_zero", {"amount": "0"}),
                ("foreign-owner", "aig_foreign", {"foreign": foreign}),
                ("wrong-fingerprint", "aig_wrong", {"mismatch": True}),
                ("double-debit", "aig_double", {"duplicate": True}),
                ("duplicate-supplier", "aig_repeat", {}),
                ("pending", "aig_pending", {"state": "running"}),
                ("missing", "aig_missing", {"amount": None}),
                ("over-quote", "aig_over", {"amount": "4.5", "quote": "3", "app_state": "failed"}),
                ("numeric-value", "aig_numeric", {"amount": 1.5}),
                ("video", "aig_video", {"mode": "text_to_video"}),
            ]:
                _seed(conn, owner, job, supplier, **kwargs)
            _seed(conn, foreign, "duplicate-foreign", "aig_repeat", amount="2")
            before = _snapshot(conn)
        endpoint = f"/api/admin/users/{iuid}"
        response = client.get(endpoint + "/analytics-v2", headers=headers)
        history = client.get(endpoint + "/history-v2?section=generations", headers=headers)
        assert response.status_code == history.status_code == 200
        details = response.json()
        costs = details["generation_economics"]
        assert Decimal(costs["polza_image_supplier_cost_rub"]) == Decimal("7.51000001")
        assert costs["polza_image_supplier_receipt_count"] == 4
        assert costs["actual_api_cost_rub"] == 0
        assert details["cash_economics"]["net_received_rub"] == 0
        jobs = {row["job_id"]: row for row in history.json()["items"]}
        matched = {key: row.get("polza_image_supplier_cost_rub") for key, row in jobs.items()
                   if row.get("polza_image_supplier_cost_rub") is not None}
        assert matched == {"ok": "3.00000001", "spent-failure": "0.01", "zero": "0", "over-quote": "4.5"}
        assert jobs["over-quote"]["status"] == "failed" and jobs["over-quote"]["tokens"]["net"] == 7
        assert "polza_image_supplier_cost_rub" not in jobs["video"]
        assert "aig_ok" not in response.text + history.text and "999.99" not in response.text + history.text
        with main.db() as conn:
            assert _snapshot(conn) == before


def test_receipt_lookup_doses_work_by_displayed_page(temp_db):
    token = make_admin()
    with main.db() as conn:
        _seed(conn, "telegram_admin", "one", "aig_first")
        _seed(conn, "telegram_admin", "two", "aig_second")
        _seed(conn, "telegram_admin", "unknown", "aig_unknown", amount=None)
        queries = []
        conn.set_trace_callback(queries.append)
        assert verified_image_costs(conn, "telegram_admin", displayed_job_ids=[]) == {}
        assert not queries
        assert verified_image_costs(conn, "telegram_admin", displayed_job_ids=["unknown"]) == {}
        assert len(queries) == 1
        assert verified_image_costs(conn, "telegram_admin", displayed_job_ids=["one"]) == {"one": Decimal("3.00000001")}
        assert len(queries) == 3 and "aig_first" in queries[-1] and "aig_second" not in queries[-1]
    with TestClient(main.app) as client:
        response = client.get("/api/admin/users/iuid-admin/history-v2?section=generations&offset=2&limit=1",
                              headers=bearer(token))
    assert response.status_code == 200
    assert [(row["job_id"], row["polza_image_supplier_cost_rub"]) for row in response.json()["items"]] == [
        ("one", "3.00000001"),
    ]
