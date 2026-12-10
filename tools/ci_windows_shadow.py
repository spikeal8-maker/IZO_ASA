"""One disposable comparison with the attested serial Windows test evidence."""
import argparse
import collections
import hashlib
import json
from pathlib import Path
import re
import sys

HEAD = "428ae0f9d05d0e597d1cb3f3ab171c26886d539b"
MODULE = re.compile(r"(backend|tools)/(?:[A-Za-z0-9_.-]+/)*test_[A-Za-z0-9_.-]+\.py")
SHA = re.compile(r"[a-f0-9]{64}")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def reference(path):
    value = read(path)
    if value["head"] != HEAD or value["run"] != 48472341693:
        raise ValueError("unexpected serial reference")
    groups = {i: {} for i in (1, 2, 3, 4)}
    seen = set()
    for module, shard, count, ids, passed, passed_ids in value["modules"]:
        if not (MODULE.fullmatch(module) and module not in seen and shard in groups
                and 0 <= passed <= count and SHA.fullmatch(ids) and SHA.fullmatch(passed_ids)):
            raise ValueError("invalid or duplicate serial module")
        groups[shard][module] = (count, ids, passed, passed_ids)
        seen.add(module)
    rows = [row for group in groups.values() for row in group.values()]
    if (len(rows), sum(r[0] for r in rows), sum(r[2] for r in rows)) != (268, 4492, 4441):
        raise ValueError("unexpected serial totals")
    if [sum(r[0] for r in g.values()) for g in groups.values()] != [940, 986, 1487, 1079]:
        raise ValueError("unexpected shard totals")
    return groups


def prepare(root, target, group, shard):
    if any(not (root / path).is_file() for path in group):
        raise ValueError("test module absent in exact source")
    source = (root / "tools/verify.ps1").read_text(encoding="utf-8-sig")
    previous = '$fullTests = @("-m", "pytest", "-q", "backend", "tools")'
    if source.count(previous) != 1:
        raise ValueError("unrecognized verifier pytest entry point")
    quoted = ", ".join(f'"{p}"' for p in sorted(group))
    source = source.replace(previous, f'$fullTests = @("-m", "pytest", "-q", "-p", "ci_windows_shadow_plugin", {quoted})')
    frontend = "if ($usesFullSuite) {\n    $previousFrontendBuildLabel"
    if source.count(frontend) != 1:
        raise ValueError("unrecognized verifier frontend entry point")
    if shard != 1:
        source = source.replace(frontend, "if ($false) {\n    $previousFrontendBuildLabel")
    target.write_text(source, encoding="utf-8-sig")


def compare(group, folder):
    metadata = read(folder / "metadata.json")
    receipt = read(folder / "test-health-receipt.json")
    timing = read(folder / "pytest-module-timing.json")
    if not (metadata["exactHead"] == metadata["expectedHead"] == receipt["exactHead"] == HEAD
            and metadata["exitCode"] == timing["pytestExitCode"] == 0
            and metadata["pytestProcessLeakCheck"] == "PASS"
            and receipt["policy"]["status"] == "PASS" and receipt["cleanup"]["count"] == 0):
        raise ValueError("test-health, cleanup or exact head differs")
    modules = timing["modules"]
    if set(modules) != set(group):
        raise ValueError("collection module set differs")

    log = (folder / "pytest-raw.log").read_text(encoding="utf-8-sig")
    passed = collections.defaultdict(list)
    for line in log.splitlines():
        if line.startswith("PASSED "):
            node = line[7:]
            raw_path, sep, name = node.partition("::")
            module = raw_path.replace(chr(92), "/")
            node = module + sep + name
            if module not in group:
                raise ValueError("pass belongs to unassigned module")
            passed[module].append(node)
    for module, (count, ids, passes, pass_hash) in group.items():
        row = modules[module]
        if (row["selected"], row["finished"], row["selectionSha256"]) != (count, count, ids):
            raise ValueError(f"{module}: collected or finished tests differ")
        nodes = passed[module]
        digest = hashlib.sha256("\n".join(sorted(nodes)).encode()).hexdigest()
        if len(set(nodes)) != len(nodes) or (len(nodes), digest) != (passes, pass_hash):
            raise ValueError(f"{module}: exact passing and skipped identities differ")

    expected = sum(r[2] for r in group.values())
    skipped = sum(r[0] - r[2] for r in group.values())
    stats = receipt["tests"]
    if [stats[k] for k in ("passed", "skipped", "failed", "xfailed", "xpassed")] != [
        expected, skipped, 0, 0, 0
    ]:
        raise ValueError("pytest totals differ")
    endings = [line for line in log.splitlines() if re.search(r" in \d+\.\d+s", line)
               and re.match(r"^\d+ passed(?:,| in )", line)]
    if len(endings) != 1 or re.search(r"subtests? (?:failed|skipped|xfailed|xpassed)", endings[0]):
        raise ValueError("missing or nonpassing subtest summary")
    subtests = re.search(r"(\d+) subtests? passed", endings[0])
    return {"head": HEAD, "passed": expected, "skipped": skipped,
            "subtestsPassed": int(subtests[1]) if subtests else 0,
            "cleanup": "PASS", "outcomeParity": "PASS"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "check"))
    parser.add_argument("shard", type=int, choices=(1, 2, 3, 4))
    parser.add_argument("root", type=Path)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    try:
        group = reference(Path(__file__).with_name("ci-windows-shadow-reference.json"))[args.shard]
        if args.action == "prepare":
            prepare(args.root, args.folder / "verify-shadow.ps1", group, args.shard)
        else:
            result = compare(group, args.folder)
            result["shard"] = args.shard
            (args.folder / "shadow-receipt.json").write_text(json.dumps(result), encoding="utf-8")
            print(json.dumps(result))
    except (OSError, KeyError, TypeError, ValueError) as error:
        print(f"SHADOW_PARITY_REJECTED: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
