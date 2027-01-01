"""Exercise the CLI's actual deterministic join, with no product imports or network."""
from copy import deepcopy

import pytest

from tools.generate_contract_graph import ROOT, generate, impact, inputs, render, verify


@pytest.fixture(scope="module")
def evidence():
    return inputs(ROOT)


def test_current_graph_is_repeatable_and_connects_observed_and_reviewed_nodes(evidence):
    data = generate(ROOT, evidence)
    assert generate(ROOT, evidence) == data
    verify(ROOT, render(data))
    graph = data["graph"]
    assert set(graph["flows"]) == {r["id"] for r in evidence["product"]["flows"]}
    for flow in graph["flows"].values():
        assert all(e["source"] in graph["sources"] and e["type"] in {"observed", "reviewed", "unknown"}
                   for e in flow["edges"])
    for name in ("text-to-image-generation", "chat-request-tools-history",
                 "billing-checkout-payment-accounting", "video-submission-result-history"):
        edges = graph["flows"][name]["edges"]
        assert {k.split(":")[0] for k in (e["to"] for e in edges) if not k.endswith(":unknown")} >= {
            "component", "api", "handler", "operation", "table", "provider-option", "effect-tokens", "result", "test",
        }
        assert any(e["to"] == "runtime-provider:unknown" and e["type"] == "unknown" for e in edges)
    assert any(e["to"] == "worker:polza-video-consumer"
               for e in graph["flows"]["video-submission-result-history"]["edges"])
    result = impact(graph, ["backend/app/services/generation_worker.py", "future/unknown.py"])
    assert "text-to-image-generation" in result["flows"]
    assert "backend/test_generation_protection.py" in result["tests"]
    assert result["unknown"] == ["future/unknown.py"] and result["advisoryOnly"]


@pytest.mark.parametrize("defect,reason", [
    ("route", "missing or duplicate"), ("symbols", "stale symbol"),
    ("owner", "conflicting route owner"), ("duplicate", "duplicate binding"),
    ("worker", "worker owner"), ("test", "missing flow reference"),
    ("service", "stale or duplicate operation"), ("table", "missing or duplicate table"),
])
def test_bad_input_fails_at_generation(evidence, defect, reason):
    data = deepcopy(evidence)
    by_id = {f["id"]: f for f in data["product"]["flows"]}
    binding = data["policy"]["bindings"][0]
    if defect == "route":
        rows = data["inventory"]["routes"]["items"]
        rows[:] = [r for r in rows if r["path"] != "/api/generate"]
    elif defect == "symbols":
        data["symbols"] = ""
    elif defect == "owner":
        by_id["image-edit-generation"]["ownerDomain"] = "chat"
    elif defect == "duplicate":
        data["policy"]["bindings"].append(binding)
    elif defect == "worker":
        next(r for r in data["runtime"]["components"] if r["id"] == "generation-consumer")["owner"] = "nobody"
    elif defect == "test":
        by_id["chat-request-tools-history"]["automatedEvidence"].append("missing/test.py")
    elif defect == "service":
        binding["operations"][0] += "_deleted"
    elif defect == "table":
        binding["tables"][0] = "removed_table"
    with pytest.raises(ValueError, match=reason):
        generate(ROOT, data)


def test_missing_or_changed_graph_fails_check(tmp_path):
    files = render({"graph": {}, "markdown": "graph\n"})
    for path in files:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("stale", encoding="utf-8")
    with pytest.raises(ValueError, match="outdated"):
        verify(tmp_path, files)
