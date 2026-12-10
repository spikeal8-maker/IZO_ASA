import asyncio
import socket
from decimal import Decimal, localcontext
import json

import httpx
import pytest

from app.integrations.polza import PolzaTransportError, request_polza_chat_completion
from app.services.polza_text_receipt import build_polza_text_receipt


@pytest.mark.parametrize(("wire", "expected"), [
    ("0E-8", "0"), ("-0.000", "0"), (0, "0"), (12, "12"),
    ("0.00000001", "0.00000001"), ("1.20E-7", "0.00000012"),
    ("1.230000000000", "1.23"), ("999999999999.99999999", "999999999999.99999999"),
    (Decimal("0.025"), "0.025"),
])
def test_actual_rub_is_exact_plain_and_json_safe(wire, expected):
    with localcontext() as low_precision:
        low_precision.prec = 2
        receipt = build_polza_text_receipt({"usage": {"cost_rub": wire}})
    assert receipt["status"] == "actual" and receipt["actualCostRub"] == expected
    assert receipt["currency"] == "RUB" and receipt["reason"] is None
    assert json.loads(json.dumps(receipt)) == receipt


@pytest.mark.parametrize("wire", [
    "", "abc", "NaN", "Infinity", "-1", "1_000", "0E-1000000000",
    "1E+999999999", Decimal("0E-1000000000"), "0.000000001",
    "9999999999999", "1"*65, True, 0.025, 10**10000, [],
], ids=lambda value: "huge-int" if type(value) is int and value > 10**12 else None)
def test_invalid_or_unrepresentable_cost_is_unknown_not_zero(wire):
    receipt = build_polza_text_receipt({"usage": {"cost_rub": wire}})
    assert receipt["status"] == "unknown" and receipt["actualCostRub"] is None
    assert receipt["reason"] in {"actual_cost_invalid", "actual_cost_unrepresentable"}


def test_agreeing_aliases_conflicts_and_no_guess():
    assert build_polza_text_receipt({"usage": {"cost": "0.025"}})["actualCostRub"] == "0.025"
    assert build_polza_text_receipt({"usage": {"cost_rub": "0.0200", "cost": Decimal("0.02")}})["actualCostRub"] == "0.02"
    result = build_polza_text_receipt({"usage": {"cost_rub": "0.02", "cost": "0.03"}})
    assert result["reason"] == "actual_cost_conflict" and result["actualCostRub"] is None
    result = build_polza_text_receipt({"usage": {"cost_rub": "0.02", "cost": False}})
    assert result["reason"] == "actual_cost_invalid" and result["actualCostRub"] is None


def test_unknown_cost_preserves_only_bounded_correlation():
    payload = {"id": "gen_581761234567890123", "usage": {"prompt_tokens": 0, "completion_tokens": 4}}
    receipt = build_polza_text_receipt(payload)
    assert receipt == {
        "provider": "polza", "currency": "RUB", "status": "unknown", "actualCostRub": None,
        "providerRequestId": payload["id"], "promptTokens": 0, "completionTokens": 4,
        "reason": "actual_cost_missing",
    }
    assert build_polza_text_receipt(None)["actualCostRub"] is None


@pytest.mark.parametrize("identifier", ["", "x"*129, "text/other", "x\n", "a<test>", "pza_fake_key", "sk-fake", 1])
def test_rejects_nonopaque_reference_and_bad_token_types(identifier):
    receipt = build_polza_text_receipt({"id": identifier, "usage": {"prompt_tokens": True, "completion_tokens": 10**12+1}})
    assert all(receipt[key] is None for key in ("providerRequestId", "promptTokens", "completionTokens"))



@pytest.mark.parametrize(("usage", "status", "amount"), [
    (b'{"cost_rub":0.00000001,"cost":1E-8}', "actual", "0.00000001"),
    (b'{"cost_rub":0.000000010000000000000000000001}', "unknown", None),
    (b'{"cost_rub":0.02,"cost":0.03}', "unknown", None),
])
def test_actual_chat_wire_money_never_rounds_or_discards_valid_reply(monkeypatch, tmp_path, usage, status, amount):
    monkeypatch.setattr(socket, "AF_UNIX", getattr(socket, "AF_UNIX", object()), raising=False)
    monkeypatch.setenv("POLZA_PRIVATE_SOCK_PATH", str(tmp_path / "chat.sock"))
    response = b'{"choices":[{"message":{"content":"OK"}}],"usage":' + usage + b'}'
    received = asyncio.run(request_polza_chat_completion(
        api_key="pza_synthetic_receipt_fixture", model_id="polza:test/model",
        messages=[{"role":"user","content":"test"}], max_tokens=8,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=response)),
    ))
    assert received["choices"][0]["message"]["content"] == "OK"
    receipt = build_polza_text_receipt(received)
    assert (receipt["status"], receipt["actualCostRub"]) == (status, amount)


def test_duplicate_wire_cost_fields_fail_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(socket, "AF_UNIX", getattr(socket, "AF_UNIX", object()), raising=False)
    monkeypatch.setenv("POLZA_PRIVATE_SOCK_PATH", str(tmp_path / "chat.sock"))
    body = b'{"choices":[{"message":{"content":"OK"}}],"usage":{"cost_rub":0.01,"cost_rub":0.02}}'
    with pytest.raises(PolzaTransportError, match="POLZA_RESPONSE_INVALID"):
        asyncio.run(request_polza_chat_completion(
            api_key="pza_synthetic_receipt_fixture", model_id="polza:test/model",
            messages=[{"role":"user","content":"test"}], max_tokens=8,
            transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body)),
        ))
