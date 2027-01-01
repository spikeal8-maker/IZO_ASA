"""Verify the bounded set of reviewed files and registrations, not a second source scanner."""
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import sys

from tools.generate_contract_graph import parse_source, route_files
from .audit_domains import _blobs
from tools.generate_context_index import build_index
from .enforce import SHA_RE, _git_bytes, _git_text


def check_maps(root: Path) -> None:
    for name in ("backend_map", "architecture_inventory", "context_index", "product_flow_map",
                 "frontend_map", "contract_graph"):
        node = name == "frontend_map"
        command = [os.getenv("IZO_NODE_PATH") or "node"] if node else [sys.executable]
        script = f"tools/generate_{name}." + ("mjs" if node else "py")
        result = subprocess.run(command + [script, "--check"], cwd=root, capture_output=True, timeout=120)
        if result.returncode:
            raise ValueError(f"generated drift: {script}")


def fingerprints(root, index):
    paths = sorted({p for card in index["cards"] for p in (card["path"], *card["source_paths"])
                    if p != "unknown"})
    if not paths:
        raise ValueError("empty context scope")
    # Use the reviewed Git objects, independent of working tree CRLF conversion.
    raw = _git_bytes(root, "ls-tree", "-r", "-z", "HEAD", "--", *paths)
    blobs = {}
    for entry in raw.decode().split("\0")[:-1]:
        fields, path = entry.split("\t", 1)
        mode, kind, oid = fields.split()
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise ValueError(f"unsupported context source: {path}")
        blobs[path] = oid
    if sorted(blobs) != paths or _git_bytes(root, "diff", "--name-only", "HEAD", "--", *paths):
        raise ValueError("uncommitted or missing context source")
    return blobs


def check_fingerprints(rows, actual):
    expected = {}
    for row in rows:
        oid, _, path = row.partition("\t")
        if not SHA_RE.fullmatch(oid) or not path or path in expected:
            raise ValueError("invalid or duplicate context fingerprint")
        expected[path] = oid
    changed = sorted(k for k in set(expected) | set(actual) if expected.get(k) != actual.get(k))
    if changed or not actual:
        raise ValueError(f"context fingerprint review required: {changed[:8]}")


def _identity(row):
    return row["method"], row["path"], row["handler"]


def baseline_routes(root, anchor, inventory):
    """Reuse the same static parser on the reviewed API files without checking them out."""
    names = _git_bytes(root, "ls-tree", "-r", "--name-only", "-z", anchor, "--",
                       "backend/main.py", "backend/app/api").decode().split("\0")
    paths = [name for name in names if name.endswith(".py") and "__pycache__" not in name.split("/")]
    if not paths or any("\n" in name or "\r" in name for name in paths):
        raise ValueError("invalid inventory source list")
    routes = []
    with TemporaryDirectory() as temp:
        copy = Path(temp) / "source.py"
        for path, source in _blobs(root, anchor, paths).items():
            copy.write_text(source, encoding="utf-8", newline="\n")
            for row in parse_source(copy)[1]:
                routes.append((row.method, row.path, row.handler, path))
    if Counter(row[:3] for row in routes) != Counter(map(_identity, inventory["routes"]["items"])):
        raise ValueError("stale reviewed route inventory")
    return set(routes)


def check_owners(live, known, locations, graph, policy):
    def claimed(value):
        return isinstance(value, str) and value.strip().casefold() not in {"", "unknown"}

    routes = {}
    for entry in policy["routeOwners"]:
        key = (*_identity(entry), entry["source"])
        if key in routes:
            raise ValueError(f"duplicate API owner: {key}")
        routes[key] = entry["owner"]
    domains, mounts = {}, {}
    for flow in graph["flows"].values():
        for edge in flow["edges"]:
            if edge["from"].startswith("api:") and edge["to"].startswith("location:"):
                location = edge["to"].removeprefix("location:")
                endpoint = edge["from"].removeprefix("api:")
                if mounts.setdefault(location, endpoint) != endpoint:
                    raise ValueError("conflicting route mount: " + location)
            if edge["to"].startswith("api:"):
                api = edge["to"][4:]
                if domains.setdefault(api, flow["owner"]) != flow["owner"]:
                    raise ValueError("conflicting product API owner: " + api)
    seen = set()
    registered = set()
    counts = Counter()
    for row in live["routes"]["items"]:
        method, path, handler = _identity(row)
        api = f"{method} {path}"
        files = locations.get(f"{api}|{handler}|{row['line']}", [])
        if len(files) != 1:
            raise ValueError("missing or duplicate API declaration: " + api)
        source = files[0]
        key = (method, path, handler, source)
        api = mounts.get(f"{source}#{row['line']}", api)
        # Relative paths may have different prefixes. Resolve reviewed mounts first.
        identity = ("" if api.startswith(method + " /api/") else source, api)
        if identity in seen:
            raise ValueError(f"duplicate route declaration: {identity}")
        seen.add(identity)
        registered.add(key)
        if key in routes and api in domains and routes[key] != domains[api]:
            raise ValueError("conflicting route owner: " + api)
        owner = routes.get(key, domains.get(api, source if key in known else None))
        if not claimed(owner):
            raise ValueError("ownerless route: " + api)
        counts[owner] += 1
    if set(routes) - registered or not registered or len(seen) != live["routes"]["count"]:
        raise ValueError("stale reviewed route or count")
    for group in ("listeners", "integrations", "workers"):
        items = live[group] if group != "workers" else [
            r for r in live["tasks"]["items"] if r["kind"] == "worker"
        ]
        if not items or len({r["id"] for r in items}) != len(items):
            raise ValueError(f"empty or duplicate {group}")
        for item in items:
            if group == "listeners":
                files = item["evidence_files"]
                if not isinstance(files, list) or not files or not all(map(claimed, files)) or not claimed(item["bind"]):
                    raise ValueError("missing listener ownership evidence")
            elif not claimed(item.get("owner" if group == "workers" else "source")):
                raise ValueError(f"ownerless {group}")
    return {"routes": len(seen), "routeOwners": len(counts), "ownerless": [], "duplicates": []}


def check_anchor(root, anchor, base):
    if (not SHA_RE.fullmatch(anchor) or not SHA_RE.fullmatch(base)
            or _git_text(root, "merge-base", anchor, base) != anchor):
        raise ValueError("review anchor must predate the candidate")


def structure(root, policy, base):
    def read(name):
        return json.loads((root / name).read_bytes())

    index = build_index(root)
    if index != read("docs/generated/context-index.json"):
        raise ValueError("stale context index")
    check_fingerprints(policy["contextBlobs"], fingerprints(root, index))
    anchor = policy["reviewedInventory"]
    check_anchor(root, anchor, base)
    if policy["version"] != 1:
        raise ValueError("invalid review anchor")
    inventory = "docs/generated/architecture-inventory.json"
    baseline = json.loads(_git_bytes(root, "show", f"{anchor}:{inventory}"))
    known = baseline_routes(root, anchor, baseline)
    ownership = check_owners(read(inventory), known, route_files(root),
                             read("docs/generated/contract-graph.json"), policy)
    return {"generated": "checked", "contextCards": len(index["cards"]),
            "reviewedBlobs": len(policy["contextBlobs"]), "ownership": ownership}
