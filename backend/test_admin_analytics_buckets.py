"""Parity coverage for analytics day boundaries and shared rolling buckets."""

import sqlite3
from contextlib import closing
from datetime import datetime

from app.services import admin_analytics as analytics
from app.services import admin_analytics_timeline as timeline


def test_timeline_day_boundaries_and_shared_utc_rolling_buckets():
    now = datetime.fromisoformat("2026-08-22T21:17:00+00:00")
    event = "2026-08-22T21:10:00+00:00"
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE jobs (created_at TEXT, mode TEXT, provider TEXT)")
        conn.execute("CREATE TABLE user_presence_samples (bucket_at TEXT, user_id TEXT, internal_user_id TEXT)")
        conn.execute("CREATE TABLE payments (status TEXT, paid_at TEXT, created_at TEXT)")
        conn.execute("INSERT INTO jobs VALUES (?, 'text_to_image', 'comfyui')", (event,))
        conn.execute("INSERT INTO user_presence_samples VALUES (?, 'test', 'test')", (event,))
        conn.execute("INSERT INTO payments VALUES ('paid', ?, ?)", (event, event))

        generation = analytics.dashboard_generation_timeline(conn, now=now, days=1)
        presence = analytics.dashboard_presence_timeline(conn, now=now, days=1)
        payment = analytics.dashboard_payment_timeline(conn, now=now, days=1)
        empty_daily = analytics.dashboard_generation_timeline(conn, now=now, days=0)

    assert generation["local_images"] == [{"date": "2026-08-22", "value": 1}]
    assert presence["active_users"] == payment["payments_paid"] == [{"date": "2026-08-23", "value": 1}]
    assert empty_daily["local_images"] == []
    for suffix, width in (("1h", 12), ("6h", 12), ("12h", 12), ("24h", 24)):
        rolling = generation[f"local_images_{suffix}"]
        assert rolling == presence[f"active_users_{suffix}"] == payment[f"payments_paid_{suffix}"]
        assert len(rolling) == width
        assert sum(point["value"] for point in rolling) == 1
        assert all(point["date"].endswith("+00:00") for point in rolling)
    assert generation["local_images_1h"][-2] == {"date": event, "value": 1}
    assert all(getattr(analytics, n) is getattr(timeline, n) for n in [
        "dashboard_generation_timeline", "dashboard_presence_timeline", "dashboard_payment_timeline",
        "MOSCOW", "IMAGE_JOB_MODES", "VIDEO_JOB_MODES"])
