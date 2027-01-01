"""Static domain boundaries in a tiny Git repository with two reviewed cards."""
import json
from pathlib import Path
import subprocess

import pytest

from tools.agent_system.audit_domains import audit_domains


INDEX = "docs/generated/context-index.json"
CHAT = "backend/app/services/chat.py"
BILL = "backend/app/services/billing.py"
APP = "frontend/src/chat/App.tsx"
PLAN = "frontend/src/plans/index.ts"
STYLE = "frontend/src/plans/panel.css"
SHARED = "backend/main.py"


def write(root, path, text):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")


def cards(root, *, related=False, duplicate=None):
    rows = [
        {"domain": "chat", "owner": "chat-team", "source_paths": [CHAT, APP, SHARED],
         "related_domains": ["billing"] if related else ["unknown"]},
        {"domain": "billing", "owner": "billing-team", "source_paths": [BILL, PLAN, STYLE, SHARED],
         "related_domains": ["unknown"]},
    ]
    if duplicate == "domain":
        rows.append(rows[1])
    elif duplicate:
        rows[0]["source_paths"].append(duplicate)
    write(root, INDEX, json.dumps({"cards": rows}))


def prepare(root: Path, *, related=False):
    for path in (CHAT, BILL, APP, PLAN, STYLE, SHARED):
        write(root, path, "")
    cards(root, related=related)
    write(root, "docs/generated/frontend-map.json", json.dumps({
        "routes": [{"entry": entry, "css": [STYLE]} for entry in (APP, PLAN)],
    }))
    write(root, CHAT, "from . import billing\n")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=Audit Test", "-c", "user.email=audit@example.invalid", "commit", "-qm", "base")
    return git("rev-parse", "HEAD")


def test_existing_ambiguity_shared_styles_and_new_declared_edges(tmp_path):
    base = prepare(tmp_path)
    write(tmp_path, APP, """// import '../plans'
const example = "import('../plans')"
/* export * from '../plans' */
const dynamic = import('../plans' + suffix)
""")
    result = audit_domains(tmp_path, base)
    assert result["delta"] == {"added": [], "removed": []}
    assert result["unknown"]["sharedSources"] == {SHARED: ["billing", "chat"]}
    assert result["unknown"]["existingUndeclared"][0]["target"] == BILL
    assert result["sharedStyles"] == 1
    cards(tmp_path, related=True)
    write(tmp_path, CHAT, "")
    write(tmp_path, APP, "export { price } from '../plans'\n")
    result = audit_domains(tmp_path, base)
    assert result == audit_domains(tmp_path, base)
    assert result["unknown"]["existingUndeclared"] == []
    assert result["delta"]["added"] == [{"from": "chat", "source": APP, "to": "billing", "target": PLAN}]
    assert result["delta"]["removed"] == [{"from": "chat", "source": CHAT, "to": "billing", "target": BILL}]


def test_new_or_no_longer_declared_imports_fail_in_their_actual_direction(tmp_path):
    base = prepare(tmp_path, related=True)
    cards(tmp_path)
    with pytest.raises(ValueError, match="undeclared cross-domain"):
        audit_domains(tmp_path, base)
    cards(tmp_path, related=True)
    for statement in (
        "import app.services.chat as chat",
        "from backend.app.services import chat as handler",
        "def lookup():\n    from .chat import start",
    ):
        write(tmp_path, BILL, statement)
        with pytest.raises(ValueError, match="undeclared cross-domain"):
            audit_domains(tmp_path, base)
    write(tmp_path, BILL, "")
    for statement in (
        'import type { Request } from "../chat/App"',
        "import '../chat/App.tsx'",
        "const app = import('../chat/App')",
    ):
        write(tmp_path, PLAN, statement)
        with pytest.raises(ValueError, match="undeclared cross-domain"):
            audit_domains(tmp_path, base)


def test_duplicate_ownership_and_invalid_baseline_fail_closed(tmp_path):
    base = prepare(tmp_path)
    for duplicate, reason in (("domain", "duplicate domain"), (BILL, "conflicting source"),
                              (STYLE, "conflicting style"), (CHAT, "duplicate ownership")):
        cards(tmp_path, duplicate=duplicate)
        with pytest.raises(ValueError, match=reason):
            audit_domains(tmp_path, base)
    with pytest.raises(ValueError, match="SHA"):
        audit_domains(tmp_path, "HEAD")
    with pytest.raises(ValueError, match="baseline"):
        audit_domains(tmp_path, "0" * 40)


@pytest.mark.parametrize("defect", ["unknown", "lost"])
def test_source_retains_reviewed_owner(tmp_path, defect):
    base = prepare(tmp_path)
    index = json.loads((tmp_path / INDEX).read_text(encoding="utf-8"))
    card = index["cards"][0]
    if defect == "unknown":
        card["owner"] = "unknown"
    else:
        card["source_paths"].remove(CHAT)
    write(tmp_path, INDEX, json.dumps(index))
    with pytest.raises(ValueError, match="domain owner"):
        audit_domains(tmp_path, base)
