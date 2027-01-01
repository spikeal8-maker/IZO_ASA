"""Coverage and drift checks against the actual, current inventory."""

import ast
from datetime import date, datetime, timezone

import pytest

from tools.generate_runtime_health import ROOT, build, generate, read


def test_runtime_inventory_is_repeatable_and_binds_real_registrations():
    today = datetime.now(timezone.utc).date()
    report = generate(today)
    assert report == generate(today)
    rows = report["components"]
    workers = [row for row in rows if row["kind"] == "worker"]
    assert len(workers) == read("docs/generated/architecture-inventory.json")["tasks"]["worker_count"]
    assert all(row["watchdog"] != "missing" for row in rows)
    assert all(row["occurrences"] for row in workers)
    critical = {"generation-consumer", "feed-video-publication", "polza-video-consumer", "polza-catalog-autorefresh"}
    for worker in workers:
        if worker["id"] in critical:
            assert worker["recoveryTests"]
            for reference in worker["recoveryTests"]:
                path, test = reference.split("::")
                tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
                assert test in {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    assert {"generation-consumer", "polza-image-consumer", "polza-video-consumer",
            "polza-catalog-autorefresh"} <= {row["id"] for row in rows}


@pytest.mark.parametrize("defect", [
    "duplicate", "worker_owner", "listener", "integration", "shutdown", "unregistered",
    "waiver", "expired", "waiver_owner", "waiver_issue", "waiver_rationale",
])
def test_unreviewed_drift_fails_closed(defect):
    health = read("architecture/runtime-health.json")
    architecture = read("architecture/contract.json")
    inventory = read("docs/generated/architecture-inventory.json")
    items = health["components"]
    feed = next(item for item in items if item["id"] == "feed-video-publication")
    reference = date(2027, 1, 1)
    if defect == "duplicate":
        items.append(feed)
    elif defect == "worker_owner":
        feed["owner"] = "somebody-else"
    elif defect in {"listener", "integration"}:
        items.remove(next(item for item in items if item["kind"] == defect))
    elif defect == "shutdown":
        feed["shutdown"] = " "
    elif defect == "unregistered":
        inventory["tasks"]["items"].remove(next(x for x in inventory["tasks"]["items"] if x["kind"] == "worker"))
    elif defect == "waiver":
        del feed["waiver"]
    elif defect == "expired":
        feed["waiver"]["expires"] = reference.isoformat()
    else:
        feed["waiver"][defect.removeprefix("waiver_")] = ""
    with pytest.raises(ValueError):
        build(health, inventory, architecture, reference)


@pytest.mark.parametrize("name", ["generation-consumer", "bot-polling"])
def test_implicit_task_ownership_does_not_replace_watchdog_review(name):
    health = read("architecture/runtime-health.json")
    target = next(item for item in health["components"] if item["id"] == name)
    del target["waiver"]
    with pytest.raises(ValueError, match="watchdog waiver required"):
        build(health, read("docs/generated/architecture-inventory.json"), read("architecture/contract.json"),
              date(2027, 1, 1))
