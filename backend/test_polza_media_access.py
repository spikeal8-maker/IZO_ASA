"""Explicit media access and paid admission on temporary customer and operator accounts."""
from contextlib import closing
from functools import partial
from uuid import uuid4

import pytest

import main
from app.services import polza_video_runtime as video, polza_video_sale as sale
from app.services.polza_media_access import PLANS, audiences
from app.services.polza_video_studio import Request, Studio, VideoStudioError
from test_polza_studio import ADMIN, BASE, MODEL, NOW, catalog, counts, studio


def account(role, plan):
    with closing(main.db()) as conn, conn:
        conn.execute("UPDATE users SET role=?,plan=? WHERE id='A'", (role, plan))


def publish(c, plans):
    row = c.get(ADMIN).json()["models"][MODEL]
    saved = c.put(ADMIN, json=dict(model=MODEL, plans=plans, enabled=True, revision=row["revision"]))
    assert saved.status_code == 200 and saved.json()["plans"] == plans


def test_existing_publication_to_admin_result_and_role_revocation(studio):
    client, _, fake = studio
    account("admin", "free")
    with client() as c:
        assert not c.get(BASE + "/offers").json()["items"]
        publish(c, [p for p in PLANS if p != "free"])
        offer, = c.get(BASE + "/offers").json()["items"]
        assert offer["model"] == MODEL and offer["tokens"] == 6
        body = dict(model=MODEL, quote=offer["quote"], prompt="Cup")
        account("user", "free")
        forged = {"X-Role": "admin"}
        assert not c.get(BASE + "/offers", headers=forged).json()["items"]
        assert c.post(BASE + "/generate", json=body, headers=forged).status_code == 403
        assert not fake.sends and counts() == (0, 0, 100)
        account("admin", "free")
        started = c.post(BASE + "/generate", json=body).json()
        result = c.post(BASE + "/poll/" + started["id"]).json()
        assert result["status"] == "completed"
        assert c.get(BASE + "/file/" + result["files"][0]).content[:4] == b"glTF"
        assert c.post(BASE + "/generate", json=body).json()["id"] == started["id"]
    assert fake.sends == 1 and counts() == (1, 1, 94)


@pytest.mark.parametrize("role,plan,expected", [
    ("user", "admin", ()), ("user", "mini", ("mini",)),
    ("admin", "plus", PLANS), ("admin", "free", PLANS),
])
def test_role_never_comes_from_a_tariff_name(studio, role, plan, expected):
    account(role, plan)
    with closing(main.db()) as conn:
        assert audiences(conn, "A") == expected
        assert audiences(conn, "demo_user") == ()
        assert audiences(conn, "missing") == ()


@pytest.mark.parametrize("role,target", [("admin", "pro"), ("user", "free")])
def test_native_video_uses_same_release_and_price_checks(studio, monkeypatch, role, target):
    account(role, "free")
    monkeypatch.setenv(video.ENABLE, "1")
    monkeypatch.setenv(video.ENV, video.SOCKET)
    monkeypatch.setattr(video, "_socket_ready", lambda: True)
    monkeypatch.setattr(video, "_ready_until", float("inf"))
    profile = dict(provider="mie", seconds=1, resolution="480p", aspect="16:9",
                   clipRub="1.62", maxKnownClipRub="3.0375")
    with closing(main.db()) as conn, conn:
        catalog.save_refreshed(conn, [{"id": sale.MODEL, "modelType": "video",
                                     sale.OBSERVED_FIELD: profile}], now=NOW)
        policy = dict(enabled=True, plans=[target], retailRub="5", creditRub="0.4", supplierCapRub="3.5")
        sale.write_policy(conn, sale.read_policy(conn)[0], policy, now_iso=NOW, audit=lambda _: None)
        monkeypatch.setenv(video.SALES, "0")
        assert video.resolve_sale(conn, "A") is None
        monkeypatch.setenv(video.SALES, "1")
        assert video.resolve_sale(conn, "B") is None
        assert video.resolve_sale(conn, "A").credits == 13
        monkeypatch.setattr(video, "_socket_ready", lambda: False)
        assert video.resolve_sale(conn, "A") is None
    assert counts() == (0, 0, 100)
    monkeypatch.setattr(video, "_socket_ready", lambda: True)

    def app():
        reserve = partial(video.reserve_result, main.gallery_quota_for_user, main._video_storage_reservation)
        return Studio(main.db, video.resolve_sale, reserve, main.charge_generation_tokens)

    with closing(main.db()) as conn:
        user = conn.execute("SELECT * FROM users WHERE id='A'").fetchone()
        assert main.gallery_quota_for_user(conn, user, "A")["video_slots"] == 0
        with pytest.raises(main.HTTPException) as locked:
            main._video_storage_reservation(conn, user, "A")
        assert locked.value.status_code == 403
    offer = app().offer("A", check_funds=lambda cost: True)
    attempt = {"key": "pzv-" + str(uuid4()), "quote_id": offer["fingerprint"]}
    result = app().submit("A", Request("Clouds"), **attempt)
    assert app().submit("A", Request("Clouds"), **attempt) == result
    assert result["tokenCost"] == 13 and counts() == (1, 1, 87)
    with pytest.raises(VideoStudioError, match="POLZA_VIDEO_STORAGE_FULL"):
        app().submit("A", Request("Forest"), key="pzv-" + str(uuid4()), quote_id=offer["fingerprint"])
    assert counts() == (1, 1, 87)


def test_free_publication_and_revocation_with_independent_wallet(studio):
    client, _, fake = studio
    account("user", "free")
    with client() as c:
        publish(c, ["plus"])
        assert not c.get(BASE + "/offers").json()["items"]
        publish(c, ["free", "plus"])
        offer, = c.get(BASE + "/offers").json()["items"]
        body = dict(model=MODEL, quote=offer["quote"], prompt="Cup")
        publish(c, ["plus"])
        assert c.post(BASE + "/generate", json=body).status_code == 403
        publish(c, ["free", "plus"])
        with closing(main.db()) as conn, conn:
            conn.execute("UPDATE users SET token_balance=0 WHERE id='A'")
        assert c.post(BASE + "/generate", json=body).status_code == 402
        assert counts() == (0, 0, 0) and fake.sends == 0
        with closing(main.db()) as conn, conn:
            conn.execute("UPDATE users SET token_balance=100 WHERE id='A'")
        result = c.post(BASE + "/generate", json=body)
        assert result.status_code == 200
        assert c.post(BASE + "/generate", json=body).json()["id"] == result.json()["id"]
    assert fake.sends == 1 and counts() == (1, 1, 94)
