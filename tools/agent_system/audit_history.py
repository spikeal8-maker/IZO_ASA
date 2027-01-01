"""Reconstruct package and rolling checkpoint evidence from immutable Git objects."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.architecture_size_contract import (
    evaluate_size_delta, is_handwritten_source, python_symbol_counts,
    source_size_policy, text_line_count, validate_size_contract,
)

from .enforce import (
    ARCHITECTURE_CONTRACT, MANIFEST_RE, SHA_RE, EnforcementError, _git_bytes, _git_text,
)
from .package import AgentPackageError, parse_manifest

INVENTORY = "docs/generated/architecture-inventory.json"
WINDOW = 3


def _changes(root, base, head):
    raw = _git_bytes(root, "diff", "--raw", "--no-renames", "--no-abbrev", "-z", base, head, "--")
    fields = iter(raw.decode("utf-8").split("\0")[:-1])
    changes = {}
    for header, path in zip(fields, fields, strict=True):
        _, mode, before, after, status = header.split()
        changes[path] = (status, before, after, mode)
    return changes


def _package(root, base, head, changes):
    paths = [path for path in changes if path.startswith("tasks/") and path.endswith(".toml")]
    if len(paths) != 1 or not MANIFEST_RE.fullmatch(paths[0]):
        raise ValueError(f"{head}: expected exactly one package manifest")
    path = paths[0]
    status, _, blob, mode = changes[path]
    if status != "A" or mode not in {"100644", "100755"}:
        raise ValueError(f"{head}: expected a new regular manifest")
    # Use the canonical parser without trusting the checkout or checking out history.
    with TemporaryDirectory() as temp:
        copy = Path(temp) / "manifest.toml"
        copy.write_bytes(_git_bytes(root, "cat-file", "blob", blob))
        manifest = parse_manifest(copy)
    if path != f"tasks/{manifest.id}.toml" or manifest.base_sha != base:
        raise ValueError(f"{head}: incompatible manifest identity or base")
    return manifest


def _inventory(data):
    counts = {
        "routes": data["routes"]["count"], "tables": len(data["schema"]["tables"]),
        "workers": data["tasks"]["worker_count"], "listeners": len(data["listeners"]),
        "integrations": len(data["integrations"]),
    }
    if data["validation"]["status"] != "ok" or any(type(n) is not int or n < 0 for n in counts.values()):
        raise ValueError("invalid architecture inventory")
    protected = {}
    for key, fields in (
        ("file_limits", ("lines",)),
        ("symbol_limits", ("routes", "top_level_classes", "top_level_functions")),
    ):
        for row in data[key]:
            if row["protected"]:
                protected.setdefault(row["path"], {}).update({field: row[field] for field in fields})
    return counts, protected


def _compare(first, last):
    before, old = first
    after, new = last
    if not old.keys() <= new.keys():
        raise ValueError("protected inventory entry missing")
    return {
        "inventory": after,
        "inventoryDelta": {k: after[k] - before[k] for k in before},
        "protectedDelta": {
            path: {k: new[path][k] - n for k, n in values.items()}
            for path, values in sorted(old.items())
        },
    }


def _sizes(changes, policy, read, candidate=None, manifest=None):
    limits = source_size_policy(policy)
    protected = {
        row["path"] for group in ("file_limits", "symbol_limits")
        for row in policy.get(group, ()) if row["protected"]
    }
    previous, current, growth, large, huge = {}, {}, {}, {}, {}
    for path, (status, before, after, mode) in sorted(changes.items()):
        source = is_handwritten_source(policy, path)
        if path not in protected and not source:
            continue
        if status != "A":
            previous[path] = read(before)
        if status == "D":
            if path in protected:
                raise ValueError(f"protected path removed: {path}")
            continue
        if mode not in {"100644", "100755"}:
            raise ValueError(f"invalid source mode: {path}")
        current[path] = read(after)
        first = text_line_count(previous.get(path, ""))
        last = text_line_count(current[path])
        if status == "A" and last > limits.normal_max_lines:
            large[path] = last
            if last > limits.soft_max_lines:
                huge[path] = last
        elif first > 0 and 100 * (last - first) > limits.trend_growth_percent * first:
            growth[path] = {"before": first, "after": last, "delta": last - first}
    if manifest is not None:
        findings = evaluate_size_delta(
            policy, candidate, changed_paths=set(changes), added_paths=current.keys() - previous.keys(),
            base_texts=previous, candidate_texts=current, change_class=manifest.change_class,
            size_reviews={item.path: item.rationale for item in manifest.size_reviews},
        )
        if findings:
            raise ValueError(f"{manifest.id}: {findings[0]['code']}")
    return {
        "growthPercent": limits.trend_growth_percent, "growth": growth,
        "normalLimit": limits.normal_max_lines, "newAboveNormal": large,
        "softLimit": limits.soft_max_lines, "newAboveSoft": huge,
    }


def _history(root, base, head):
    if not all(isinstance(s, str) and SHA_RE.fullmatch(s) for s in (base, head)):
        raise ValueError("expected exact commit SHAs")
    if _git_text(root, "rev-parse", "HEAD") != head or _git_text(root, "merge-base", base, head) != base:
        raise ValueError("checkout or base mismatch")

    @lru_cache(maxsize=256)
    def read(blob):
        return _git_bytes(root, "cat-file", "blob", blob).decode("utf-8")

    @lru_cache
    def snapshot(sha):
        policy = json.loads(read(f"{sha}:{ARCHITECTURE_CONTRACT}"))
        if validate_size_contract(policy) or source_size_policy(policy).trend_window_packages != WINDOW:
            raise ValueError(f"{sha}: invalid checkpoint policy")
        counts, protected = _inventory(json.loads(read(f"{sha}:{INVENTORY}")))
        for group, field in (("file_limits", "lines"), ("symbol_limits", "routes")):
            if any(row["protected"] and field not in protected.get(row["path"], {})
                   for row in policy.get(group, ())):
                raise ValueError(f"{sha}: protected inventory entry missing")
        return policy, (counts, protected)

    def package(start, end, changes):
        manifest = _package(root, start, end, changes)
        policy, before = snapshot(start)
        updated, after = snapshot(end)
        sizes = _sizes(changes, policy, read, updated, manifest)
        for path in sorted(changes.keys() & before[1].keys()):
            for blob, inventory in zip(changes[path][1:3], (before, after)):
                source = read(blob)
                metrics = inventory[1][path]
                actual = {"lines": text_line_count(source)}
                if "routes" in metrics:
                    actual.update(python_symbol_counts(source, path))
                if any(actual[name] != value for name, value in metrics.items()):
                    raise ValueError(f"{end}: stale protected inventory for {path}")
        return {
            "packageId": manifest.id, "baseSha": start, "headSha": end,
            "changedFiles": len(changes), **_compare(before, after),
            **sizes,
        }

    # Evaluate a whole PR or merge against its target, never just the final fixup.
    candidate = package(base, head, _changes(root, base, head))
    chain = _git_text(root, "rev-list", "--first-parent", "--max-count=33", base).splitlines()
    completed = []
    for end, start in zip(chain, chain[1:]):
        changes = _changes(root, start, end)
        docs_only = all(
            path.startswith("docs/") and path.endswith(".md") or path == "README.md"
            or MANIFEST_RE.fullmatch(path) for path in changes
        )
        if docs_only:
            if any(MANIFEST_RE.fullmatch(path) for path in changes):
                _package(root, start, end, changes)
            continue
        completed.append(package(start, end, changes))
        if len(completed) == WINDOW:
            break
    if len(completed) != WINDOW:
        raise ValueError("incomplete three-package checkpoint history")
    completed.reverse()
    start = completed[0]["baseSha"]
    policy, before = snapshot(start)
    checkpoint = {
        "required": True, "packages": completed, "baseSha": start, "headSha": base,
        **_compare(before, snapshot(base)[1]),
        **_sizes(_changes(root, start, base), policy, read),
    }
    review = any(part["growth"] or part["newAboveNormal"] for part in (candidate, checkpoint, *completed))
    return {
        "candidate": candidate, "checkpoint": checkpoint,
        "nextAction": "review growth and plan extraction" if review else "continue package checks",
    }


def build_history(root: Path, base: str, head: str) -> dict:
    try:
        return _history(root, base, head)
    except (AgentPackageError, EnforcementError, AttributeError, KeyError, TypeError, SyntaxError, OSError) as exc:
        raise ValueError(f"incomplete package evidence: {exc}") from exc


def verify_history(root: Path, base: str, head: str, receipt_dict: dict) -> None:
    """Compare the history section including JSON types. Never trust a receipt's SHA range."""
    expected = build_history(root, base, head)
    if receipt_dict != expected or json.dumps(receipt_dict, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError("missing or inconsistent package history or architecture checkpoint")
