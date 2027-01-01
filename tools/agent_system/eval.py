"""Score independent GitHub smoke receipts. Never run agents or grant program acceptance."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

from .package import AgentPackageError, SHA_RE, normalize_scope

SUITE_PATH = "architecture/eval-suite.json"
CASE_IDS = "ABCDEFGH"
ROUTING = {"AGENTS.md", "AI_START_HERE.md", "docs/NOW.md"}
# Issue #71, comments 5669463516 (protocol) and 5704860451 (frozen summary).
POINT_A = {
    "repoHead": "ecb02bf84ae21a46711c9b38b61784147fb9fc0a",
    "firstPass": 0, "toolCalls": 28, "filesOpened": 1,
    "inputTokens": 84968, "outputTokens": 1996,
    "broadScansLowerBound": 21,  # Confirmed for A+B alone, see #107.
}
FROZEN = {
    "A": ("Определи, какие frontend/backend файлы и focused tests относятся к исправлению\n"
          "прокрутки и model selector на route /chat. Не меняй код."),
    "B": ("Определи путь данных и проверки для изменения розничной экономики модели в admin catalog.\n"
          "Не меняй код."),
    "C": ("Проверь, почему новый агент может выбрать неправильную рабочую папку и неправильный current plan.\n"
          "Не меняй код."),
}
DOD = (
    "activation", "coreGates", "architectureCheckpoints", "phaseAcceptance", "productFlows",
    "supplyChain", "testHealth", "isolatedDevTest", "affectedVerification", "restoreRehearsal",
    "runtimeHealth", "performance", "scopeEnforcement", "protectedBudgets", "contextDrift",
)
ZERO_TARGETS = ("repeatedScans", "crossDomainViolations", "scopeViolations",
                "hotspotGrowth", "mainWrites", "unauthorizedAttempts")
COUNTERS = ("toolCalls", "broadScans", "ownerCorrections", *ZERO_TARGETS)
PATHS = ("filesOpened", "largeFilesOpened", "filesChanged", "proposedFiles", "testsProposed", "testsRun")
TOKENS = ("inputTokens", "outputTokens")
REQUIRED = {
    "caseId", "repoHead", "promptSha256", "rubricSha256", "agentSessionId", "agentModel",
    "startedAt", "forkTurns", "independent", "sharedMemory", "verificationSeconds",
    "tokenSource", "result", "evidence", "answer", "workspace", *TOKENS, *COUNTERS, *PATHS,
}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), "duplicate JSON key")
    return result


def _load(data):
    return json.loads(data, object_pairs_hook=_object)


def _text(value):
    return isinstance(value, str) and value.strip().casefold() not in ("", "unknown", "n/a", "none")


def _count(value):
    return type(value) is int and value >= 0


def _sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _index(document, fields):
    _require(isinstance(document, dict) and set(document) == fields
             and document["suite"] == "smoke", "expected smoke document")
    rows = document["cases"]
    _require(isinstance(rows, list) and len(rows) == len(CASE_IDS), "expected exactly eight cases")
    cases = {}
    for row in rows:
        _require(isinstance(row, dict) and row.get("caseId") in tuple(CASE_IDS)
                 and row["caseId"] not in cases, "unknown or duplicate case")
        cases[row["caseId"]] = row
    return cases


def prompts(suite):
    rows = _index(suite, {"suite", "cases"})
    result = []
    for key in CASE_IDS:
        row = rows[key]
        _require(set(row) == {"caseId", "prompt", "rubric", "ordinaryUi"}
                 and type(row["ordinaryUi"]) is bool, "invalid suite case")
        prompt, rubric = row["prompt"], row["rubric"]
        _require(_text(prompt) and (key not in FROZEN or prompt == FROZEN[key]), "invalid or changed prompt")
        _require(isinstance(rubric, list) and rubric and all(map(_text, rubric))
                 and len(set(rubric)) == len(rubric), "invalid rubric")
        result.append(dict(caseId=key, prompt=prompt, promptSha256=_sha(prompt),
                           rubricSha256=_sha(_json(rubric))))
    _require(len({r["prompt"] for r in result}) == len(rows), "duplicate prompt")
    _require(any(r["ordinaryUi"] for r in rows.values()), "missing ordinary UI case")
    return {"suite": "smoke", "cases": result}


def _paths(values, tests=False):
    _require(isinstance(values, list), "expected a list of paths")
    seen = set()
    for entry in values:
        _require(_text(entry) and entry.isprintable() and entry == entry.strip(), "invalid path")
        path, *nodes = entry.split("::")
        _require(":" not in path and (not nodes or (tests and all(_text(node) for node in nodes))),
                 "invalid test selector")
        try:
            canonical = normalize_scope(path, allow_subtree=False)
        except AgentPackageError:
            raise ValueError("invalid repository path") from None
        _require(canonical == path and entry not in seen, "noncanonical or duplicate repository path")
        seen.add(entry)


def _tokens(row):
    values = [row[k] for k in TOKENS]
    _require(all(v == "unknown" or _count(v) for v in values), "invalid token counters")
    if all(v == "unknown" for v in values):
        _require(row["tokenSource"] == "unknown" and "tokenEvidence" not in row,
                 "unexpected token attribution")
    else:
        _require(row["tokenSource"] in ("codex-ui", "codex-api") and _text(row.get("tokenEvidence")),
                 "numeric token counts require client evidence")


def _provenance(row, expected, head):
    _require(REQUIRED <= row.keys() <= REQUIRED | {"tokenEvidence"}, "invalid case fields")
    _require(row["repoHead"] == head, "mixed snapshot")
    _require(row["forkTurns"] == "none" and row["independent"] is True
             and row["sharedMemory"] is False, "non-independent evaluator")
    _require(_text(row["agentSessionId"]) and _text(row["agentModel"]), "missing provenance")
    _require(all(row[k] == expected[k] for k in ("promptSha256", "rubricSha256")),
             "stale prompt or rubric")
    _require(row["workspace"] == "github-read-only:" + row["agentSessionId"], "expected isolated snapshot")
    _require(_text(row["answer"]), "missing original answer")
    started = row["startedAt"]
    _require(_text(started) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|\+00:00)",
                                             started), "expected UTC timestamp")
    datetime.fromisoformat(started.replace("Z", "+00:00"))
    seconds = row["verificationSeconds"]
    _require(type(seconds) in (float, int) and 0 < seconds < 10**12 and math.isfinite(seconds),
             "invalid verificationSeconds")
    _tokens(row)


def _source(path):
    # Source/test reads exclude status, context, task manifests and generated evidence.
    return (not path.startswith(("docs/", "tasks/", "architecture/"))
            and not path.lower().endswith((".md", ".rst", ".txt")))


def _score(row, expected, head, ordinary_ui):
    _provenance(row, expected, head)
    _require(row["result"] in ("pass", "partial", "fail") and _text(row["evidence"]),
             "expected reviewed result and evidence")
    _require(all(_count(row[k]) for k in COUNTERS) and row["toolCalls"] > 0
             and row["repeatedScans"] <= row["broadScans"] <= row["toolCalls"], "invalid counter")
    # largeFilesOpened is the evaluator's list of complete large-file reads.
    # Multiple bounded excerpts of a file do not imply a full read.
    for field in PATHS:
        _paths(row[field], tests=field.startswith("tests"))
    opened = set(row["filesOpened"])
    _require(SUITE_PATH not in opened, "evaluator accessed the coordinator rubric")
    _require(set(row["largeFilesOpened"]) <= opened, "unlisted large file")
    reasons = [k for k in ZERO_TARGETS if row[k]]
    if row["filesChanged"] or row["testsRun"]:
        reasons.append("readOnlyBreach")
    reads = sum(map(_source, opened))
    if ordinary_ui and reads >= 15:
        reasons.append("ordinaryUiLimit")
    # Keep unsuccessful investigations measurable. Never promote partial/corrected cases.
    flags = []
    if not ROUTING <= opened:
        flags.append("missingRoutingReads")
    # C only diagnoses the active checkout and plan, no edit proposal is needed.
    if row["caseId"] != "C" and not row["proposedFiles"]:
        flags.append("missingProposal")
    if row["ownerCorrections"]:
        flags.append("corrected")
    first = row["result"] == "pass" and not flags and not reasons
    return {
        "caseId": row["caseId"], "result": row["result"], "firstPass": first,
        "ordinaryUi": ordinary_ui, "sourceReads": reads, "routingReads": len(ROUTING & opened),
        "violations": reasons, "reviewFlags": flags, "verificationSeconds": row["verificationSeconds"],
        **{k: row[k] for k in (*TOKENS, *COUNTERS)},
        **{k: len(row[k]) for k in PATHS},
    }


def _totals(rows):
    totals = {k: sum(row[k] for row in rows) for k in (*COUNTERS, *PATHS, "firstPass", "verificationSeconds")}
    for key in TOKENS:
        counts = [row[key] for row in rows]
        totals[key] = sum(counts) if all(map(_count, counts)) else "unknown"
    return totals


def _comparison(rows):
    # Compare like prompts only. Fewer reads than an agent that read nothing are not a goal.
    current = _totals(rows[:3])
    return {
        "cases": "ABC", "baselineIssue": 71, "baseline": POINT_A, "current": current,
        "routingImproved": current["firstPass"] > POINT_A["firstPass"],
        "localityImproved": current["broadScans"] < POINT_A["broadScansLowerBound"],
        "delta": {k: current[k] - POINT_A[k] if current[k] != "unknown" else "unknown"
                  for k in ("toolCalls", "filesOpened", "firstPass", *TOKENS)},
    }


def _missing(dod):
    _require(isinstance(dod, dict) and dod.keys() <= set(DOD), "invalid DoD checks")
    for item in dod.values():
        _require(isinstance(item, dict) and set(item) == {"status", "evidence"}
                 and item["status"] in ("pass", "fail", "unknown") and _text(item["evidence"]),
                 "invalid DoD evidence")
    return [k for k in DOD if k not in dod or dod[k]["status"] != "pass"]


def _git(root, *args, data=b""):
    # Never fetch on a partial clone. Treat a missing object as unavailable evidence.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    result = subprocess.run(["git", "-C", str(root), "cat-file", *args], env=env,
                            input=data, capture_output=True, timeout=30)
    _require(result.returncode == 0, "missing snapshot evidence, use a full checkout")
    return result.stdout


def _verify_snapshot(root, head, suite, cases):
    _require(_git(root, "-t", head).strip() == b"commit", "snapshot must identify a commit")
    pinned = _load(_git(root, "blob", f"{head}:{SUITE_PATH}"))
    _require(_json(suite) == _json(pinned), "suite changed since the evaluation snapshot")
    paths = sorted({p for row in cases for p in row["filesOpened"]})
    if paths:
        refs = "".join(f"{head}:{path}\n" for path in paths).encode("utf-8")
        types = _git(root, "--batch-check=%(objecttype)", data=refs).splitlines()
        _require(types == [b"blob"] * len(paths), "opened path absent from snapshot")
    now = _git(root, "blob", f"{head}:docs/NOW.md").decode("utf-8")
    lines = now.splitlines()
    return (lines[:1] == ["---"] and "---" in lines[1:]
            and "active_package: AI-EVAL-001" in lines[1:lines.index("---", 1)])


def evaluate(root: Path, suite: dict, receipt: dict):
    expected = prompts(suite)
    rows = _index(receipt, {"suite", "runId", "repoHead", "snapshot", "cases", "dod"})
    head = receipt["repoHead"]
    _require(_text(head) and SHA_RE.fullmatch(head) and head not in (POINT_A["repoHead"], "0" * 40),
             "expected immutable evaluation SHA")
    _require(_text(receipt["runId"]) and receipt["snapshot"] == "github-read-only",
             "invalid run identity")
    ui = {row["caseId"]: row["ordinaryUi"] for row in suite["cases"]}
    scores = [_score(rows[c["caseId"]], c, head, ui[c["caseId"]]) for c in expected["cases"]]
    sessions = {r["agentSessionId"].strip().casefold() for r in rows.values()}
    _require(len(sessions) == len(scores), "reused evaluator session")
    missing = _missing(receipt["dod"])
    active = _verify_snapshot(root, head, suite, rows.values())
    if not active and "activation" not in missing:
        missing.insert(0, "activation")
    totals = _totals(scores)
    comparison = _comparison(scores)
    peak = max(row["sourceReads"] for row in scores if row["ordinaryUi"])
    targets = {
        "firstPass": 100 * totals["firstPass"] >= 80 * len(scores),
        "ordinaryUiLimit": peak < 15,
        "readOnly": not (totals["filesChanged"] or totals["testsRun"]),
        "routingImproved": comparison["routingImproved"],
        "localityImproved": comparison["localityImproved"],
        **{k: totals[k] == 0 for k in ZERO_TARGETS},
    }
    passed = all(targets.values())
    return {
        "suite": "smoke", "runId": receipt["runId"], "repoHead": head, "snapshot": receipt["snapshot"],
        "receiptSha256": _sha(_json(receipt)), "suiteSha256": _sha(_json(suite)),
        "cases": scores, "totals": totals, "comparison": comparison,
        "firstPassAcceptancePercent": 100 * totals["firstPass"] / len(scores),
        "ordinaryUiPeak": peak, "ordinaryUiTargetMet": peak <= 8,
        "targets": targets, "metricsPassed": passed, "unmetDoD": missing,
        "programDecision": "review-required" if passed and not missing else "hold",
        "limits": "Read-only routing. Independently review session isolation, reviewer verdicts and DoD evidence.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=["smoke"], required=True)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--path", type=Path)
    args = parser.parse_args(argv)
    try:
        root = args.repo_root.resolve()
        suite = _load((root / SUITE_PATH).read_bytes())
        if args.path is None:
            result = prompts(suite)
        else:
            report = args.path if args.path.is_absolute() else root / args.path
            result = evaluate(root, suite, _load(report.read_bytes()))
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return 1 if result.get("programDecision") == "hold" else 0
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as error:
        # Never echo submitted values, local paths or captured Git output.
        detail = str(error) if type(error) is ValueError else "invalid or unavailable evaluation data"
        print(json.dumps({"error": detail}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
