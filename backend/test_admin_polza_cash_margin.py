"""Isolated Polza supplier receipt accounting test."""
import pytest


def test_cash_remainder_counts_verified_media_once_and_keeps_unknown_separate(monkeypatch):
    import json
    import sqlite3
    from decimal import Decimal
    from backend.app.services import admin_analytics as analytics

    monkeypatch.setattr(analytics, "verified_image_costs", lambda *_: {"pic": Decimal("3.00000001")})
    monkeypatch.setattr(analytics, "verified_video_costs", lambda *_: {"video": Decimal("1.62")})
    monkeypatch.setattr(analytics, "verified_native_video_observations",
                        lambda *_: {"video": Decimal("1.62"), "held": Decimal("50")})
    monkeypatch.setattr(analytics, "_video_cost_calibration", lambda *_: {})
    monkeypatch.setattr(analytics, "_scalar", lambda *_: 0)

    def generic(settings, *_args, **_kwargs):
        kind = settings["kind"]
        return {"cost_kind": kind, "actual_cost_rub": settings.get("value", 0) if kind == "actual" else 0,
                "unreconciled_cost_rub": settings.get("value", 0) if kind != "actual" else 0,
                "actual_cost_usd": 0, "unreconciled_cost_usd": 0}

    monkeypatch.setattr(analytics, "_generation_economics", generic)
    with sqlite3.connect(":memory:") as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE token_ledger(user_id, delta, reason, meta_json);
            CREATE TABLE jobs(id, user_id, mode, provider, status, settings_json, created_at, started_at, completed_at);
            CREATE TABLE payments(internal_user_id, amount, status);
            CREATE TABLE refunds(internal_user_id, amount, status);
            INSERT INTO payments VALUES ('owner',100,'paid'), ('foreign',700,'paid');
            INSERT INTO refunds VALUES ('owner',10,'completed');
        """)
        rows = [("pic", "actual", 9.0), ("video", "unreconciled_estimate", 8.0),
                ("chat", "actual", 2.50), ("unknown", "unreconciled_estimate", 5)]
        for job, kind, value in rows:
            conn.execute("INSERT INTO jobs VALUES (?, 'u', 'text_to_image','polza','completed',?,NULL,NULL,NULL)",
                         (job, json.dumps({"kind": kind, "value": value})))
        value = analytics._finance_projection(conn, "owner", "u")
    cash, receipt = value["cash_economics"], value["generation_economics"]
    assert cash["net_received_rub"] == 90
    assert cash["margin_before_local_cost_rub"] == pytest.approx(82.88)
    assert cash["potential_margin_after_unreconciled_rub"] == pytest.approx(77.88)
    assert receipt["polza_image_supplier_cost_rub"] == "3.00000001"
    assert receipt["polza_video_supplier_cost_rub"] == "1.62"
    assert receipt["polza_video_native_unsettled_cost_rub"] == "50"
    assert receipt["polza_video_native_unsettled_count"] == 1
