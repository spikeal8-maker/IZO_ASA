"""Compare only imports between modules claimed by the canonical context cards.

related_domains is directed. Shared entrypoints with historical overlapping
claims have no inferred owner. Stylesheet consumers are not ownership claims.
The coordinating audit verifies freshness of the two generated maps separately.
"""
from __future__ import annotations

import ast
from collections import defaultdict
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
import subprocess

from .symbol import CONTEXT_INDEX, FRONTEND_MAP, _mask_ts, _ts_dependency


def _blobs(root, sha, paths):
    """Fetch only the nominated blobs in one batch, never check out the base."""
    names = sorted(paths)
    if not names:
        return {}
    result = subprocess.run(
        ["git", "-C", str(root), "cat-file", "--batch"],
        input="".join(f"{sha}:{name}\n" for name in names).encode(),
        capture_output=True, timeout=30,
    )
    if result.returncode:
        raise ValueError("domain baseline unavailable")
    stream = BytesIO(result.stdout)
    files = {}
    for name in names:
        header = stream.readline().split()
        if len(header) != 3 or header[1] != b"blob":
            raise ValueError(f"missing baseline source: {name}")
        files[name] = stream.read(int(header[2])).decode("utf-8-sig")
        if stream.read(1) != b"\n":
            raise ValueError("invalid domain baseline")
    return files


def _claims(index):
    rules = {}
    owners = defaultdict(set)
    for card in index["cards"]:
        domain = card["domain"]
        if not domain or domain == "unknown" or domain in rules or card["owner"].strip().lower() in {"", "unknown"}:
            raise ValueError(f"invalid or duplicate domain owner: {domain}")
        rules[domain] = set(card["related_domains"]) - {"unknown"}
        for path in card["source_paths"]:
            if not path.startswith(("backend/", "frontend/")):
                continue
            if re.search(r"[\x00-\x1f:\\]", path) or ".." in path.split("/") or str(PurePosixPath(path)) != path:
                raise ValueError("invalid domain source path")
            if domain in owners[path]:
                raise ValueError(f"duplicate ownership declaration: {path}")
            owners[path].add(domain)
    if not rules or any(not related <= rules.keys() for related in rules.values()):
        raise ValueError("invalid domain dependency declarations")
    return rules, dict(owners)


def _python_targets(source, text):
    parent = PurePosixPath(source).parent.parts
    for node in ast.walk(ast.parse(text, filename=source)):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.ImportFrom):
            parts = (node.module or "").split(".") if node.module else []
            if node.level:
                if node.level > len(parent):
                    continue
                parts = [*parent[:len(parent) - node.level + 1], *parts]
            names = [parts, *([*parts, n.name] for n in node.names if n.name != "*")]
        else:
            names = [n.name.split(".") for n in node.names]
        for name in names:
            if not name:
                continue
            module = "/".join(name if name[0] == "backend" else ["backend", *name])
            yield module + ".py"
            yield module + "/__init__.py"


def _ts_targets(source, text):
    # Reuse symbol tooling to skip comments and quoted examples. Read only
    # literal relative specifiers, including side effects and re-exports.
    masked = _mask_ts(text)
    for token in re.finditer(r"(?<![\w$.])(?:from\b|import\b(?:\s*\()?)", masked):
        match = re.match(r"""\s*(['"])(\.[^'"\r\n]+)\1""", text[token.end():])
        if not match:
            continue
        if token[0].endswith("(") and not re.match(r"\s*[,)]", text[token.end() + match.end():]):
            continue  # An expression such as import("./base" + suffix) is not static.
        path = _ts_dependency(source, match[2])
        yield path
        if path.endswith(".js"):
            path = path[:-3]
        for extension in (".tsx", ".ts", "/index.tsx", "/index.ts"):
            yield path + extension


def _sources(owners):
    return {p for p, claims in owners.items() if len(claims) == 1 and
            ((p.startswith("backend/") and p.endswith(".py")) or
             (p.startswith("frontend/") and p.endswith((".ts", ".tsx"))))}


def _edges(owners, files, cache):
    links = set()
    for path, text in files.items():
        domain, = owners[path]
        if (path, text) not in cache:
            parser = _python_targets if path.endswith(".py") else _ts_targets
            cache[path, text] = set(parser(path, text))
        for target in cache[path, text] & owners.keys():
            if len(owners[target]) == 1 and domain not in owners[target]:
                links.add((domain, path, next(iter(owners[target])), target))
    return links


def _rows(edges):
    return [{"from": a, "source": src, "to": b, "target": dst} for a, src, b, dst in sorted(edges)]


def _read(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"invalid domain evidence: {name}")
    return path.read_text(encoding="utf-8-sig")


def audit_domains(root: Path, base: str) -> dict:
    if not re.fullmatch(r"[a-f0-9]{40}", base):
        raise ValueError("exact domain baseline SHA required")
    root = root.resolve()
    try:
        index = CONTEXT_INDEX.as_posix()
        before_rules, before = _claims(json.loads(_blobs(root, base, [index])[index]))
        rules, owners = _claims(json.loads(_read(root, index)))
        shared = {p: sorted(names) for p, names in sorted(owners.items()) if len(names) > 1}
        lost = sorted(p for p in before.keys() - owners.keys() if (root / p).is_file())
        if lost:
            raise ValueError(f"source no longer has a domain owner: {lost[:4]}")
        for path in shared:
            if not owners[path] <= before.get(path, set()):
                kind = "style" if path.endswith(".css") else "source"
                raise ValueError(f"conflicting {kind} ownership: {path} {shared[path]}")

        cache = {}
        old = _edges(before, _blobs(root, base, _sources(before)), cache)
        new = _edges(owners, {p: _read(root, p) for p in sorted(_sources(owners))}, cache)
        legacy = {edge for edge in old if edge[2] not in before_rules[edge[0]]}
        unresolved = {edge for edge in new if edge[2] not in rules[edge[0]]}
        if unresolved - legacy:
            raise ValueError(f"undeclared cross-domain import: {_rows(unresolved - legacy)[0]}")

        # A stylesheet can be consumed by several routes. Only explicit
        # source_paths in context cards can claim exclusive ownership.
        consumers = defaultdict(set)
        for route in json.loads(_read(root, FRONTEND_MAP))["routes"]:
            for path in route["css"]:
                consumers[path].add(route["entry"])
        return {
            "delta": {"added": _rows(new - old), "removed": _rows(old - new)},
            "unknown": {"sharedSources": shared, "existingUndeclared": _rows(unresolved)},
            "domains": len(rules), "crossDomainImports": len(new),
            "styles": len(consumers), "sharedStyles": sum(len(v) > 1 for v in consumers.values()),
        }
    except (OSError, KeyError, TypeError, AttributeError, SyntaxError, subprocess.SubprocessError) as exc:
        raise ValueError("invalid domain evidence") from exc
