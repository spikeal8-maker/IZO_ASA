"""Verify the standalone paid relay spec without starting Compose or using Polza."""
import ast
import importlib.util
import io
from pathlib import Path

import yaml

OPS = Path(__file__).resolve().parents[1] / "ops/docker/dev"
SPEC = yaml.safe_load((OPS / "compose.polza-chat.yml").read_text(encoding="utf-8"))
SERVICE = SPEC["services"]["polza-chat"]


def test_compose_is_standalone_nonpublic_and_opt_in():
    assert set(SPEC) == {"services", "networks"} and set(SPEC["services"]) == {"polza-chat"}
    assert SERVICE["profiles"] == ["polza-chat"] and SERVICE["pull_policy"] == "never"
    assert SERVICE["networks"] == ["polza-chat-egress"] and SPEC["networks"] == {"polza-chat-egress": {}}
    assert not ({"ports", "expose", "network_mode", "privileged", "secrets", "env_file"} & SERVICE.keys())
    assert SERVICE["entrypoint"] == ["python", "-B", "/polza_chat_relay.py"]
    assert SERVICE["image"].startswith("$" + "{IZO_POLZA_RELAY_IMAGE:?")
    assert set(SERVICE["environment"]) == {"POLZA_CHAT_RELAY_MODELS"}
    assert SERVICE["environment"]["POLZA_CHAT_RELAY_MODELS"].startswith("$" + "{IZO_POLZA_CHAT_MODELS:?")


def test_unprivileged_resource_and_mount_boundaries():
    assert SERVICE["read_only"] is True and SERVICE["user"] == "10006:10001"
    assert SERVICE["cap_drop"] == ["ALL"] and SERVICE["security_opt"] == ["no-new-privileges:true"]
    assert (SERVICE["cpus"], SERVICE["mem_limit"], SERVICE["pids_limit"]) == (0.5, "160m", 16)
    mounts = SERVICE["volumes"]
    assert all(r["type"] == "bind" and r["bind"]["create_host_path"] is False for r in mounts)
    assert len(mounts) == 2 and mounts[0]["target"] == "/polza_chat_relay.py" and mounts[0]["read_only"] is True
    assert mounts[1]["target"] == "/run/izo-polza-chat" and mounts[1].get("read_only") is not True
    assert mounts[0]["source"].startswith("$" + "{IZO_POLZA_CHAT_RELAY_FILE:?")
    assert mounts[1]["source"].startswith("$" + "{IZO_POLZA_CHAT_SOCKET_DIR:?")


def test_exact_health_probe_matches_real_handler_and_never_reaches_vendor(monkeypatch):
    check = SERVICE["healthcheck"]
    assert check["test"][:3] == ["CMD", "python", "-c"] and check["timeout"] == "3s"
    script = check["test"][3]
    assert 's.connect("/run/izo-polza-chat/polza-chat.sock")' in script
    tree = ast.parse(script)
    call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "sendall")
    packet = ast.literal_eval(call.args[0])
    assert b"Authorization:" not in packet and b"Host: polza-relay.invalid" in packet
    parser = importlib.util.spec_from_file_location("polza_chat_health_test", OPS / "polza_chat_relay.py")
    relay = importlib.util.module_from_spec(parser)
    parser.loader.exec_module(relay)

    def unexpected(*args):
        raise AssertionError("health probe forwarded to Polza")

    monkeypatch.setattr(relay, "forward", unexpected)
    output = io.BytesIO()

    class TestHandler(relay.Handler):
        def setup(self):
            self.rfile, self.wfile = io.BytesIO(packet), output

        def finish(self):
            pass

    TestHandler(None, None, None)
    comparison = next(n for n in ast.walk(tree) if isinstance(n, ast.Compare))
    status = ast.literal_eval(comparison.comparators[0])
    assert status == b"403" == output.getvalue().split()[1]
    assert b"RELAY_FORBIDDEN" in output.getvalue()

