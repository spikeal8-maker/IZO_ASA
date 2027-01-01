"""Validate optional Compose fragments against actual backend contracts. No Docker or I/O to a provider."""
from pathlib import Path, PurePosixPath

import pytest
import yaml

from app.integrations import polza, polza_studio
from app.services import polza_retail_admin, polza_video_runtime

ROOT = Path(__file__).resolve().parents[1] / "ops/docker/dev"


def compose(name):
    return yaml.safe_load((ROOT / ("compose.polza-" + name + ".yml")).read_text(encoding="utf-8"))


@pytest.mark.parametrize("kind,base,variable,socket", [
    ("studio", "studio", "IZO_POLZA_STUDIO_UNIX_SOCKET", polza_studio.SOCKET),
    ("video", "video", polza_video_runtime.ENV, polza_video_runtime.SOCKET),
    ("chat", "catalog-chat", polza.POLZA_PRIVATE_SOCK_ENV, "/run/izo-polza-chat/polza-chat.sock"),
])
def test_existing_network_and_shared_socket(kind, base, variable, socket):
    relay = "polza-" + kind
    stack = compose(base)["services"][relay]
    link = compose(kind + "-link")
    services = link["services"]
    assert set(services) == {"backend", relay}
    assert set(services["backend"]) == {"environment", "volumes"}
    assert set(services[relay]) <= {"environment", "healthcheck"}
    network, = stack["networks"]
    assert set(link["networks"]) == {network}
    spec = link["networks"][network]
    assert spec["external"] is True and "_EGRESS_NETWORK:?" in spec["name"]
    mount, = services["backend"]["volumes"]
    assert mount["target"] == str(PurePosixPath(socket).parent)
    assert mount["read_only"] is True and mount["bind"]["create_host_path"] is False
    writer, = [v for v in stack["volumes"] if v["target"] == mount["target"]]
    assert writer["source"] == mount["source"] and not writer.get("read_only")
    assert services["backend"]["environment"][variable] == socket


def test_studio_and_video_disabled_by_default_and_independent(monkeypatch):
    cfg = compose("studio-link")["services"]
    back = cfg["backend"]["environment"]
    relay = cfg["polza-studio"]
    assert relay["environment"]["POLZA_STUDIO_RELAY_ENABLE"] == back["IZO_POLZA_STUDIO_ENABLED"]
    assert ":?" in back["IZO_POLZA_STUDIO_ENABLED"]
    assert back["IZO_POLZA_STUDIO_PILOT_MODEL"].startswith("${IZO_POLZA_STUDIO_PILOT_MODEL:?")
    assert "/studio/ready-v3" in relay["healthcheck"]["test"][-1]
    monkeypatch.setenv("IZO_POLZA_STUDIO_UNIX_SOCKET", back["IZO_POLZA_STUDIO_UNIX_SOCKET"])
    monkeypatch.setenv("IZO_POLZA_STUDIO_ENABLED", "0")
    assert not polza_studio.enabled()
    monkeypatch.setenv("IZO_POLZA_STUDIO_ENABLED", "1")
    assert polza_studio.enabled()
    for flag in (polza_video_runtime.SALES, "IZO_POLZA_STUDIO_I2V_ENABLED"):
        assert back[flag] == compose("studio")["services"]["polza-studio"]["environment"][flag]
        assert back[flag].endswith(":-0}")
    assert back["IZO_POLZA_STUDIO_VIDEO_ENABLED"].endswith(":-0}")
    video = compose("video-link")["services"]
    worker = video["backend"]["environment"]
    transport = video["polza-video"]["environment"]
    assert worker[polza_video_runtime.ENABLE] == transport["POLZA_VIDEO_RELAY_ENABLE"]
    assert worker[polza_video_runtime.SALES] == back[polza_video_runtime.SALES]
    assert transport["POLZA_VIDEO_RELAY_SUBMIT_ENABLE"].endswith(":-0}")


def test_catalog_chat_is_an_explicit_alternative_to_fixed_list(monkeypatch):
    cfg = compose("chat-link")["services"]
    back = cfg["backend"]["environment"]
    flag = "IZO_POLZA_CHAT_CATALOG_ENABLED"
    assert back[flag] == cfg["polza-chat"]["environment"][flag] and ":?" in back[flag]
    monkeypatch.setenv(flag, "1")
    monkeypatch.setenv("POLZA_CHAT_RELAY_MODELS", "fixture/chat")
    assert not polza_retail_admin.catalog_chat_enabled()
    monkeypatch.setenv("POLZA_CHAT_RELAY_MODELS", back["POLZA_CHAT_RELAY_MODELS"])
    assert polza_retail_admin.catalog_chat_enabled()
