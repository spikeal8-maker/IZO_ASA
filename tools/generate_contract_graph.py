"""Verify the reviewed graph against canonical maps, without loading product modules."""
from __future__ import annotations

import argparse
import ast
import json
import os
from pathlib import Path
import subprocess
import sys

if __package__:
    from .generate_backend_map import parse_source
    from .generate_product_flow_map import build_map
else:
    from generate_backend_map import parse_source
    from generate_product_flow_map import build_map

ROOT = Path(__file__).resolve().parents[1]
OUT = Path("docs/generated/contract-graph")
NODE_BIN = os.getenv("IZO_NODE_PATH") or "node"
NODE = """
import { readFileSync } from 'node:fs'
import { generate } from './tools/contract_graph.mjs'
const result = generate(JSON.parse(readFileSync(0, 'utf8')))
process.stdout.write(JSON.stringify(result))
"""


def read(root, name):
    return json.loads((root / name).read_text(encoding="utf-8"))


def route_files(root):
    paths = {}
    api = root / "backend/app/api"
    for path in [root / "backend/main.py", *sorted(api.rglob("*.py"))]:
        if "__pycache__" in path.parts:
            continue
        _, routes = parse_source(path)
        for route in routes:
            key = f"{route.method} {route.path}|{route.handler}|{route.line}"
            paths.setdefault(key, []).append(path.relative_to(root).as_posix())
    return paths


def inputs(root):
    product = build_map(root)
    if product != read(root, "docs/generated/product-flow-map.json"):
        raise ValueError("stale product flow map")
    return {
        "product": product,
        "locations": route_files(root),
        "policy": read(root, "architecture/contract-graph.json"),
        "frontend": read(root, "docs/generated/frontend-map.json"),
        "inventory": read(root, "docs/generated/architecture-inventory.json"),
        "runtime": read(root, "architecture/runtime-health.json"),
        "symbols": (root / "backend/SYMBOL_MAP.md").read_text(encoding="utf-8"),
    }


def check_references(root, payload):
    """Only parse explicitly bound declarations. Route discovery stays in the inventory."""
    declarations = {}
    for flow in payload["product"]["flows"]:
        for name in flow["sourcePaths"] + flow["frontendPaths"] + flow["automatedEvidence"]:
            if name != "unknown" and not (root / name).is_file():
                raise ValueError("missing flow reference " + name)
    policy = payload["policy"]
    for lane in policy["routerBindings"]:
        path = (root / lane["router"]).resolve()
        if not path.is_relative_to(root / "backend/app/api/routers"):
            raise ValueError("invalid mounted router")
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        factories = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == lane["factory"]]
        prefixes = [
            kw.value.value for fn in factories for n in ast.walk(fn)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "APIRouter"
            for kw in n.keywords if kw.arg == "prefix" and isinstance(kw.value, ast.Constant)
        ]
        if prefixes != [lane["prefix"]]:
            raise ValueError("stale mounted prefix: " + lane["router"])
    for binding in policy["bindings"] + policy["routerBindings"]:
        for operation in binding["operations"]:
            name, _, symbol = operation.partition("#")
            path = (root / name).resolve()
            if not path.is_relative_to(root / "backend") or not path.is_file() or path.suffix != ".py":
                raise ValueError("missing service " + name)
            if name not in declarations:
                tree = ast.parse(path.read_text(encoding="utf-8-sig"))
                declarations[name] = [
                    n.name for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                ]
            if declarations[name].count(symbol) != 1:
                raise ValueError("stale or duplicate operation " + operation)


def generate(root, payload):
    check_references(root, payload)
    result = subprocess.run(
        [NODE_BIN, "--input-type=module", "--eval", NODE], cwd=root,
        input=json.dumps(payload).encode(), capture_output=True, timeout=30,
    )
    if result.returncode:
        raise ValueError("contract graph: " + result.stderr.decode(errors="replace")[:1200])
    data = json.loads(result.stdout)
    for flow in data["graph"]["flows"].values():
        for path in flow["paths"]:
            if not (root / path).is_file():
                raise ValueError("stale resource " + path)
    return data


def render(data):
    return {
        OUT.with_suffix(".json"): json.dumps(data["graph"], ensure_ascii=False, separators=(",", ":")) + "\n",
        OUT.with_suffix(".md"): data["markdown"],
    }


def verify(root, files):
    stale = [str(p) for p, content in files.items()
             if not (root / p).is_file() or (root / p).read_text(encoding="utf-8") != content]
    if stale:
        raise ValueError("outdated: " + ", ".join(stale))


def impact(graph, paths):
    """Return suggestions only. A partial dependency graph cannot waive other gates."""
    matched = {key: f for key, f in graph["flows"].items() if set(f["paths"]).intersection(paths)}
    known = {p for f in matched.values() for p in f["paths"]}
    return {
        "flows": sorted(matched),
        "tests": sorted({t for f in matched.values() for t in f["tests"] if t != "unknown"}),
        "unknown": sorted(set(paths) - known),
        "advisoryOnly": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--affected", action="append", metavar="PATH")
    args = parser.parse_args()
    try:
        subprocess.run([NODE_BIN, "tools/generate_frontend_map.mjs", "--check"], cwd=ROOT, check=True,
                       stdout=subprocess.DEVNULL, timeout=60)
        data = generate(ROOT, inputs(ROOT))
        files = render(data)
        if args.check or args.affected:
            verify(ROOT, files)
        else:
            for path, content in files.items():
                (ROOT / path).write_text(content, encoding="utf-8", newline="\n")
        if args.affected:
            print(json.dumps(impact(data["graph"], args.affected), sort_keys=True))
        else:
            print("ok: contract graph", len(data["graph"]["flows"]), "flows")
    except (OSError, ValueError, SyntaxError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
