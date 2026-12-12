"""Temporary upstream balance failure is not permanent model absence."""
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.integrations.polza_health import ProviderHealth
from test_polza_text_route import (
    POLZA_MODEL_ID,
    _app,
    _configured_fixture_socket,
    _database,
    _deps,
    _FakePolzaState,
    _seed_polza_setup,
)

pytestmark = pytest.mark.usefixtures("_configured_fixture_socket")


@pytest.mark.parametrize("reason", ["PROVIDER_UNAVAILABLE", "RATE_LIMITED", "INVALID_RESPONSE", "BALANCE_UNKNOWN"])
def test_fast_temporary_probe_remains_pending_until_confirmed(reason, tmp_path):
    path = tmp_path / "polza_transport_recovery.sqlite"
    _database(path)
    _seed_polza_setup(path)
    provider = _FakePolzaState()
    deps = _deps(path, fake_state=provider)
    clock = [0.0]
    readings = []

    async def probe(_key):
        readings.append(1)
        if len(readings) == 1:
            if reason == "BALANCE_UNKNOWN":
                return {"verified": True, "keyUsageRub": {"limit_remaining": None},
                        "balanceRub": {"amount": "20"}}
            return {"verified": False, "reason": reason}
        return {"verified": True, "keyUsageRub": {"limit_remaining": None},
                "balanceRub": {"amount": "20", "available": "20"}}

    app = _app(replace(deps, polza_health_probe=probe))
    app.state.izo_polza_provider_health = ProviderHealth(clock=lambda: clock[0])
    with TestClient(app) as client:
        for tick in (0.0, 19.9):
            clock[0] = tick
            soft = client.get("/api/phone/chat/models").json()
            assert soft.get("modelsPending") is True
            assert not any(row["provider"] == "polza" for row in soft["models"])
            assert any(row["provider"] == "local" for row in soft["models"])
            assert len(readings) == 1
        clock[0] = 20.1
        ready = client.get("/api/phone/chat/models").json()
        assert "modelsPending" not in ready
        assert [row["id"] for row in ready["models"] if row["provider"] == "polza"] == [POLZA_MODEL_ID]
    assert readings == [1, 1]
    assert provider.send_count == 0


@pytest.mark.parametrize("reason", [
    "KEY_REJECTED", "ACCESS_DENIED", "LIMIT_EXHAUSTED", "SPENDABLE_ZERO",
    "WALLET_KEY_REJECTED", "WALLET_ACCESS_DENIED",
])
def test_definitive_account_cannot_offer_paid_models_and_does_not_poll(reason, tmp_path):
    path = tmp_path / "polza_wallet_definitive.sqlite"
    _database(path)
    _seed_polza_setup(path)
    provider = _FakePolzaState()

    async def probe(_key):
        if reason in {"KEY_REJECTED", "ACCESS_DENIED"}:
            return {"verified": False, "reason": reason}
        if reason.startswith("WALLET_"):
            return {"verified": True, "keyUsageRub": {"limit_remaining": None},
                    "balanceReason": reason.removeprefix("WALLET_")}
        return {"verified": True, "keyUsageRub": {"limit_remaining": "0" if reason=="LIMIT_EXHAUSTED" else None},
                "balanceRub": {"amount": "20", "available": "0" if reason=="SPENDABLE_ZERO" else "20"}}

    app = _app(replace(_deps(path, fake_state=provider), polza_health_probe=probe))
    with TestClient(app) as client:
        blocked=client.get("/api/phone/chat/models").json()
        assert "modelsPending" not in blocked
        assert not any(row["provider"] == "polza" for row in blocked["models"])
        assert any(row["provider"] == "local" for row in blocked["models"])
    assert provider.send_count == 0
