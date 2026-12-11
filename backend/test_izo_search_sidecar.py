"""IZO-ASA-SEARCH-SIDECAR-001: donor byte-identity and private profile bounds.

Deterministic and offline: no Docker, no network, no live secrets. Donor
receipts are the git blob SHAs of the five imported files at
spikeal8-maker/asa-lab@0d79d0eca005443ee4e5e627d9b6606ba97564ca, verified
read-only through the GitHub contents API (receipts recorded in
docs/izo-free-search-runbook.md).
"""
import hashlib
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SEARCH = ROOT / "infra" / "search"
OPS = ROOT / "ops" / "docker" / "dev"
SPEC = json.loads((OPS / "compose.izo-search.yml").read_text(encoding="utf-8"))
SERVICE = SPEC["services"]["search"]

DONOR_COMMIT = "0d79d0eca005443ee4e5e627d9b6606ba97564ca"
DONOR_BLOBS = {
    "Dockerfile": "61c61c25ed802175fa867999f2fd668d22af467f",
    "settings.json": "bfdbbede65c0c21b00750072f74b3045b4da4c19",
    "start.py": "05e78eccf58bd8a8fbd7473573dc0033669e4776",
    "asa_search_app.py": "df68e8d6d953634052428ddc302def6e5b5012c2",
    "LICENSE": "dba13ed2ddf783ee8118c6a581dbf75305f816a3",
}


def git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def donor_bytes(name: str) -> bytes:
    # The donor stores canonical UTF-8 LF without BOM; a Windows checkout may
    # normalize line endings, so comparisons use the canonical form.
    return (SEARCH / name).read_bytes().replace(b"\r\n", b"\n")


def test_donor_files_are_byte_identical_to_imported_commit():
    assert {path.name for path in SEARCH.iterdir() if path.name != "__pycache__"} == set(DONOR_BLOBS)
    for name, blob in DONOR_BLOBS.items():
        raw = (SEARCH / name).read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), f"{name} must not carry a BOM"
        assert git_blob_sha(donor_bytes(name)) == blob, f"{name} drifted from the donor"


def test_settings_keep_the_closed_free_engine_list_and_privacy_defaults():
    settings = json.loads(donor_bytes("settings.json"))
    keep = settings["use_default_settings"]["engines"]["keep_only"]
    assert set(keep) == {"bing", "duckduckgo", "wikipedia", "bing images", "duckduckgo images"}
    assert {engine["name"] for engine in settings["engines"] if not engine.get("disabled")} == set(keep)
    search = settings["search"]
    assert search["safe_search"] == 2 and search["default_lang"] == "ru-RU"
    assert search["formats"] == ["json"] and search["autocomplete"] == ""
    server = settings["server"]
    assert server["public_instance"] is False and server["image_proxy"] is False
    assert server["limiter"] is False and "secret_key" not in server
    general = settings["general"]
    assert general["debug"] is False and general["enable_metrics"] is False
    assert all(plugin.get("active") is False for plugin in settings["plugins"].values())
    assert not re.search(rb"api[_-]?key|token|password", donor_bytes("settings.json"), re.IGNORECASE)


def test_dockerfile_pins_the_immutable_upstream_and_stays_nonroot():
    text = donor_bytes("Dockerfile").decode("utf-8")
    assert "searxng/searxng:2026.10.25-54ca1d9cf@sha256:" in text
    assert "23482d8ecf7ddf66029479468ea04c1bb11d2b65785a17a7e629e2ffd13296ca" in text
    assert 'asa.search.upstream.revision="54ca1d9cfb08674f66261d7f351b063558dfcc62"' in text
    assert "org.opencontainers.image.licenses=\"AGPL-3.0-or-later\"" in text
    assert "GRANIAN_ACCESS_LOG=false" in text and "GRANIAN_LOG_LEVEL=error" in text
    assert "SEARXNG_SETTINGS_PATH=/tmp/asa-search/settings.yml" in text
    assert "\nUSER 977:977\n" in text
    assert text.rstrip().endswith(
        'ENTRYPOINT ["/usr/local/searxng/.venv/bin/python", "/usr/local/share/asa-search/start.py"]'
    )
    assert not re.search(rb"api[_-]?key|password|PRIVATE KEY", donor_bytes("Dockerfile"), re.IGNORECASE)


def test_license_is_agpl_and_the_app_boundary_disables_all_logging():
    license_text = donor_bytes("LICENSE").decode("utf-8")
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in license_text and "Version 3" in license_text
    app = donor_bytes("asa_search_app.py").decode("utf-8")
    assert "logging.disable(logging.CRITICAL)" in app and "AGPL-3.0-or-later" in app


def test_start_py_validates_the_signing_secret_and_never_logs():
    namespace = {"__name__": "asa_search_start"}
    exec(compile(donor_bytes("start.py"), "start.py", "exec"), namespace)
    template = (SEARCH / "settings.json").read_text(encoding="utf-8")
    synthetic = "ab" * 32  # 64-hex test value, not a live token
    assert namespace["configuration"](template, synthetic)["server"]["secret_key"] == synthetic
    assert namespace["configuration"](template, "AB" * 32)["server"]["secret_key"] == "AB" * 32
    for invalid in ("", "0" * 63, "0" * 65, "z" * 64, None):
        with pytest.raises(ValueError):
            namespace["configuration"](template, invalid)
    source = (SEARCH / "start.py").read_text(encoding="utf-8")
    assert 'os.environ.pop("ASA_SEARCH_SECRET", None)' in source


def test_compose_is_private_opt_in_and_has_no_public_surface():
    assert set(SPEC) == {"services", "networks"} and set(SPEC["services"]) == {"search"}
    assert SERVICE["profiles"] == ["izo-search"] and SERVICE["pull_policy"] == "never"
    assert SERVICE["networks"] == ["izo-search-egress"]
    assert SPEC["networks"] == {"izo-search-egress": {}}
    assert not {"ports", "expose", "network_mode", "privileged", "secrets",
                "env_file", "volumes"} & SERVICE.keys()
    assert SERVICE["image"].startswith("${IZO_SEARCH_IMAGE:?")


def test_compose_enforces_hardening_and_resource_caps():
    assert SERVICE["user"] == "977:977"
    assert SERVICE["read_only"] is True
    assert SERVICE["tmpfs"] == [
        "/tmp:size=64m,mode=1777",
        "/etc/searxng:size=1m,mode=0700,uid=977,gid=977",
        "/var/cache/searxng:size=32m,mode=0700,uid=977,gid=977",
    ]
    assert SERVICE["cap_drop"] == ["ALL"]
    assert SERVICE["security_opt"] == ["no-new-privileges:true"]
    assert SERVICE["cpus"] == 1.0 and SERVICE["mem_limit"] == "512m"
    assert SERVICE["mem_reservation"] == "128m" and SERVICE["pids_limit"] == 128
    assert set(SERVICE["environment"]) == {"ASA_SEARCH_SECRET"}
    assert SERVICE["environment"]["ASA_SEARCH_SECRET"].startswith("${ASA_SEARCH_SECRET:?")


def test_healthcheck_stays_local_and_the_live_compose_never_references_the_sidecar():
    check = SERVICE["healthcheck"]
    assert check["test"][:3] == ["CMD", "/usr/local/searxng/.venv/bin/python", "-c"]
    assert "127.0.0.1:8080/healthz" in check["test"][3]
    base = (OPS / "compose.yml").read_text(encoding="utf-8")
    assert "izo-search" not in base and "compose.izo-search" not in base


def test_runbook_owns_the_revision_receipts_and_package_identity():
    text = (ROOT / "docs" / "izo-free-search-runbook.md").read_text(encoding="utf-8")
    assert DONOR_COMMIT in text and "IZO-ASA-SEARCH-SIDECAR-001" in text
    assert all(blob in text for blob in DONOR_BLOBS.values())
