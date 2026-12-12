from app.services.image_model_publication import public_access_for_plan


def test_paid_image_tariff_preview_exposes_only_working_public_options():
    allowed, locked, dead, unsupported, admin_only, disabled = (
        "prov/allowed", "prov/locked", "prov/dead", "prov/mode",
        "prov/admin", "prov/disabled",
    )
    keys = [allowed, locked, dead, unsupported, admin_only, disabled]
    config = {
        "published": keys,
        "enabled": {"edit": keys[:-1]},
        "access": {"edit": {"mini": [allowed], "pro": [locked, dead, unsupported, disabled],
                           "business": [locked], "admin": [admin_only]}},
    }
    capabilities = [{"id": key, "modes": ["edit"] if key != unsupported else ["text_to_image"]} for key in keys]
    def preview(confirmed):
        return public_access_for_plan(
            "mini", valid_plans=("free", "mini", "plus", "pro", "business", "admin"), tariff={},
            config=config, capability_catalog=capabilities, mode_labels={"edit": "Edit"}, quality_presets=("fast",),
            option_builder=lambda model, _cap: {"id": model}, quality_model=lambda *_: locked,
            verified_cloud_ids=confirmed, tariff_titles={"pro": "Pro Studio", "business": "Business"},
        )["modes"]["edit"]
    view = preview(set(keys) - {dead})
    assert {row["id"] for row in view["models"]} == {"server:local_flux_klein", allowed}
    published = {row["id"]: row for row in view["publishedModels"]}
    assert set(published) == {"server:local_flux_klein", allowed, locked}
    assert published[locked] == {
        "id": locked, "available": False, "requiredPlans": ["pro", "business"],
        "requiredPlanLabels": {"pro": "Pro Studio", "business": "Business"},
    }
    assert view["presets"]["fast"] != locked
    outage = preview(set())
    assert outage["models"] == outage["publishedModels"] == [{"id": "server:local_flux_klein"}]

def test_image_provider_outage_never_projects_an_unverified_locked_row():
    import asyncio
    from app.services.image_model_publication import verified_image_cloud_rows

    calls = []
    healthy = {"configured": True, "ok": True, "credits": {"ok": True, "calculated_balance": 5}}
    async def catalog():
        calls.append("catalog")
        return [{"id": "p/allowed", "endpointVerified": True},
                {"id": "p/missing-endpoint", "endpointVerified": False},
                {"id": "p/no-price", "endpointVerified": True},
                {"id": "p/not-published", "endpointVerified": True}]
    async def check(status):
        async def key():
            return status
        return await verified_image_cloud_rows(
            {"p/allowed", "p/missing-endpoint", "p/no-price"}, {"p/allowed", "p/missing-endpoint", "p/not-published"},
            get_key=key, get_catalog=catalog,
        )
    for status in [
        {**healthy, "ok": False},
        {**healthy, "credits": {"ok": True, "calculated_balance": 0}},
        {**healthy, "data": {"limit_remaining": False}},
        {**healthy, "availability": {"state": "service_error"}},
    ]:
        assert asyncio.run(check(status)) == []
    assert calls == []
    assert asyncio.run(check(healthy)) == [{"id": "p/allowed", "endpointVerified": True}]
    assert calls == ["catalog"]
