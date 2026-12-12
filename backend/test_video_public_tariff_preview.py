import main
from test_support.video_generation import MODEL, video_api

from app.services.video_pricing import visible_models


def test_video_tariff_lock_is_metadata_not_selectability():
    mode = "text_to_video"
    local, locked, admin, inactive = "provider/local", "provider/locked", "provider/admin", "provider/inactive"
    catalog = [{"id": name, "modes": [mode]} for name in (local, locked, admin, inactive)]
    config = {"published": [local, locked, admin, inactive], "enabled": {mode: [local, locked, admin]},
              "access": {mode: {"mini": [local], "pro": [locked, inactive], "admin": [admin]}}}
    def items(ready):
        return {row["id"]: row for row in visible_models(
            catalog, config, mode, "mini", False, public_plan_labels={"mini": "Mini", "pro": "Creator Pro", "admin": "Admin"},
            locked_preview_supplier_ready=ready,
        )}
    assert set(items(False)) == {local}
    rows = items(True)
    assert set(rows) == {local, locked} and rows[local]["available"] is True
    assert rows[locked]["available"] is False
    assert rows[locked]["requiredPlans"] == ["pro"]
    assert rows[locked]["requiredPlanLabels"] == {"pro": "Creator Pro"}


def test_video_picker_does_not_advertise_unverified_tier_upgrade(video_api, monkeypatch):
    unquoted = {**MODEL, "pricingSkus": {}}
    mode = "text_to_video"
    with main.db() as conn:
        conn.execute("UPDATE users SET role='user', plan='free' WHERE id='video-user'")
    saved = main._saved_setting

    def setting(key):
        if key == "openrouter_video_models":
            return {"published": [MODEL["id"]], "enabled": {mode: [MODEL["id"]]},
                    "access": {mode: {"pro": [MODEL["id"]]}}}
        return saved(key)

    async def catalog(force=False):
        return [MODEL]

    async def unverified_catalog(force=False):
        return [unquoted]

    monkeypatch.setattr(main, "_saved_setting", setting)
    monkeypatch.setattr(main, "fetch_openrouter_video_catalog", catalog)
    response = video_api.get("/api/video/config")
    assert response.status_code == 200
    items = {row["id"]: row for row in response.json()["modes"][mode]}
    assert items[MODEL["id"]]["available"] is False
    assert items[MODEL["id"]]["requiredPlans"] == ["pro"]

    monkeypatch.setattr(main, "fetch_openrouter_video_catalog", unverified_catalog)
    response = video_api.get("/api/video/config")
    assert response.status_code == 200
    assert MODEL["id"] not in {row["id"] for row in response.json()["modes"][mode]}


def test_video_picker_hides_a_catalogue_with_unconfirmed_conversion(video_api, monkeypatch):
    async def no_rate():
        return {}

    monkeypatch.setattr(main, "fetch_usd_rub_rate", no_rate)
    response = video_api.get("/api/video/config")
    assert response.status_code == 200
    assert MODEL["id"] not in {row["id"] for row in response.json()["modes"]["text_to_video"]}
