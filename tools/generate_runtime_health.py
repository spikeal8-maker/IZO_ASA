"""Join reviewed runtime evidence to the generated inventory, without importing the app."""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ("owner", "startup", "persistence", "retry", "recovery", "healthEvidence", "degraded", "watchdog", "shutdown")
ADAPTERS = {"polza-account", "polza-catalog", "polza-chat", "polza-image", "polza-video", "polza-studio"}


def read(path: str) -> dict:
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def index(items: list[dict]) -> dict:
    by_id = {}
    for item in items:
        identity = item["kind"], item["id"]
        if identity in by_id:
            raise ValueError(f"duplicate ownership: {identity}")
        by_id[identity] = item
    return by_id


def validate_waiver(row: dict, as_of: date) -> None:
    waiver = row.get("waiver")
    if waiver is None:
        manual = {"generation-consumer", "bot-polling", "feed-video-publication"}
        if row.get("watchdog") in {"missing", "none"} or row["id"] in manual:
            raise ValueError(f"watchdog waiver required: {row['id']}")
        return
    if (waiver.get("owner") != row["owner"] or waiver.get("issue") != "#119"
            or not waiver.get("rationale", "").strip()):
        raise ValueError(f"incomplete waiver: {row['id']}")
    if date.fromisoformat(waiver.get("expires", "")) <= as_of:
        raise ValueError(f"expired waiver: {row['id']}")
    if row["watchdog"] == "missing":
        row["watchdog"] = f"Waived under {waiver['issue']} until {waiver['expires']}. See rationale."


def build(health: dict, inventory: dict, policy: dict, as_of: date) -> dict:
    if health["schema_version"] != 1 or inventory["validation"]["status"] != "ok":
        raise ValueError("unverified input")
    reviewed = index(health["components"])
    registered = [r for r in policy["task_registrations"] if r["kind"] == "worker"]
    observed = [r for r in inventory["tasks"]["items"] if r["kind"] == "worker"]
    if (any(not r.get("occurrences") for r in observed)
            or [{k: v for k, v in r.items() if k != "occurrences"} for r in observed] != registered
            or any(inventory[k] != policy[k] for k in ("listeners", "integrations"))):
        raise ValueError("architecture inventory is stale")

    canonical = index([
        *observed,
        *(dict(r, kind="listener") for r in inventory["listeners"]),
        *(dict(r, kind="integration") for r in inventory["integrations"]),
    ])
    expected = set(canonical) | {("adapter", item) for item in ADAPTERS} | {("instance", "polza-image-consumer")}
    if expected != set(reviewed):
        raise ValueError(f"runtime coverage mismatch: {sorted(expected ^ set(reviewed))}")

    components = []
    for key in sorted(reviewed):
        kind, name = key
        source = canonical.get(key, {})
        row = dict(reviewed[key])
        if kind == "worker":
            if row["owner"] != source["owner"]:
                raise ValueError(f"worker owner drift: {name}")
            for field in ("call_source", "occurrences", "role", "startup", "persistence", "recovery", "watchdog"):
                row[field] = source[field]
        elif kind == "instance":
            if row["parent"] != "generation-consumer" or row["owner"] != canonical["worker", row["parent"]]["owner"]:
                raise ValueError(f"instance owner drift: {name}")
        elif kind == "listener":
            for field in ("bind", "port", "required_local", "evidence_files"):
                row[field] = source[field]
        elif not (ROOT / row["owner"]).is_file() or source.get("source", row["owner"]) != row["owner"]:
            raise ValueError(f"integration owner drift: {name}")
        for field in FIELDS:
            if not isinstance(row.get(field), str) or not row[field].strip():
                raise ValueError(f"missing {field}: {key}")
        validate_waiver(row, as_of)
        components.append(row)
    return {"schema_version": 1, "usage": health["usage"], "components": components}


def generate(as_of: date) -> dict:
    return build(read("architecture/runtime-health.json"), read("docs/generated/architecture-inventory.json"),
                 read("architecture/contract.json"), as_of)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Validate only, without writing any files")
    args = parser.parse_args()
    evidence = generate(datetime.now(timezone.utc).date())
    if not args.check:
        print(json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True))
