"""POLZA-READONLY-CATALOG-001: strict private-socket catalog acceptance.

Three layers, no real network anywhere:
1. A representative fixture mirroring the measured production response
   (1Panel 1f8f317: 782055 bytes, 387 rows, all RUB, top_provider.pricing
   prompt_per_million/completion_per_million) through the real service;
2. The synthetic relay handler contract, driven in memory (no sockets):
   allowed GET, wrong path/method denied, any Authorization rejected and
   never served or forwarded, request bodies rejected;
3. The exact synthetic end-to-end: REAL app code (router + catalog service)
   plus the relay as separate processes in Docker with --network=none and
   unprivileged users, talking only over a Unix socket on a shared volume —
   including missing/malformed socket and offline defaults with no TCP
   fallback. Skipped when Docker or the verified local image is absent.

The relay here is a bounded TEST fixture, not a production route; production
relay provisioning stays a separate owner-approved step (catalog defaults to
offline until a matching private route exists).
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from backend.app.services import polza_catalog as svc

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCKER_IMAGE = os.environ.get(
    "E2E_PC_POLZA_IMAGE", "izo-asa-dev-backend:cbdc977da17e9ff6e62e39d6f1adf21f3d6b097d"
)
SOCKET_DIR = "/run/izo-polza-catalog"
MEASURED_BYTES = 782_055  # the current-host read-only production measurement


# --- representative fixture: measured production shape and scale ----------------


def representative_catalog(rows: int = 387) -> bytes:
    """Deterministic fixture in the exact measured shape: RUB, top_provider."""
    data = []
    for index in range(rows):
        data.append({
            "id": f"synth/model-{index:03d}",
            "name": f"Synthetic Model {index:03d}",
            "description": "Representative synthetic catalog row mirroring the measured production shape. " * 24,
            "context_length": 131_072,
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            "top_provider": {
                "context_length": 131_072,
                "pricing": {
                    "currency": "RUB",
                    "prompt_per_million": f"{1 + index % 50}.{index % 100:02d}",
                    "completion_per_million": f"{5 + index % 90}.{index % 97:02d}",
                },
            },
        })
    return json.dumps({"object": "list", "data": data}, ensure_ascii=False).encode("utf-8")


FIXTURE_BYTES = representative_catalog()


def test_representative_fixture_covers_the_measured_production_scale():
    assert len(FIXTURE_BYTES) > MEASURED_BYTES, "fixture must be representative of the measured size"
    assert len(FIXTURE_BYTES) <= svc.CATALOG_MAX_BYTES, "the catalog cap must sit above the fixture"
    payload = json.loads(FIXTURE_BYTES)
    assert len(payload["data"]) == 387


def test_real_service_accepts_the_representative_fixture_over_the_socket_shape():
    def handler(request: httpx.Request):
        assert not any(key.lower() == "authorization" for key in request.headers)
        return httpx.Response(200, content=FIXTURE_BYTES, headers={"content-type": "application/json"})

    rows = asyncio.run(svc.fetch_private_catalog(transport=httpx.MockTransport(handler)))
    assert len(rows) == 387
    assert all(row["pricingVerified"] and row["currency"] == "RUB" for row in rows)
    assert all(row["inputPerMillionRub"] and row["outputPerMillionRub"] for row in rows)


# --- synthetic relay (test fixture) and its in-memory handler contract ----------

RELAY_SOURCE = '''\
"""Synthetic anonymous catalog relay — TEST FIXTURE, not a production route.

Serves exactly one credential-free GET /api/v1/models from a fixture file
plus a /healthz probe. Any Authorization is rejected and never forwarded;
wrong paths and methods are denied; no redirect is ever produced.
"""
import os
import socketserver
import sys
from http.server import BaseHTTPRequestHandler

MODELS_PATH = "/api/v1/models"


class Handler(BaseHTTPRequestHandler):
    fixture_path = None

    def log_message(self, *_):
        return

    def reply(self, status, data=b""):
        self.send_response_only(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        if data:
            self.wfile.write(data)

    def do_GET(self):
        if self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Content-Length") not in (None, ["0"]):
            self.reply(400, b'{"error":{"code":"RELAY_BODY_INVALID"}}')
            return
        if self.path == "/healthz":
            self.reply(200, b'{"ok":true}')
            return
        if self.path != MODELS_PATH:
            self.reply(403, b'{"error":{"code":"RELAY_FORBIDDEN"}}')
            return
        if self.headers.get_all("Authorization"):
            # Any credential is rejected here and never leaves this process.
            self.reply(401, b'{"error":{"code":"RELAY_UNAUTHORIZED"}}')
            return
        with open(self.fixture_path, "rb") as handle:
            self.reply(200, handle.read())

    def deny(self):
        self.reply(403, b'{"error":{"code":"RELAY_FORBIDDEN"}}')

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = do_CONNECT = deny


class Server(getattr(socketserver, "UnixStreamServer", socketserver.TCPServer)):
    request_queue_size = 8

    def handle_error(self, request, client_address):
        return


def main():
    socket_path, fixture_path = sys.argv[1], sys.argv[2]
    Handler.fixture_path = fixture_path
    with Server(socket_path, Handler) as server:
        os.chmod(socket_path, 0o660)
        server.serve_forever()


if __name__ == "__main__":
    main()
'''

APP_RUN_SOURCE = '''\
"""Synthetic app harness: the REAL router + catalog service over ASGI.

Modes prove the full contract inside one container: happy (socket relay),
missing (absent socket), malformed (regular file at the socket path) and
offline (env unset). Every mode must never fall back to any other route.
"""
import asyncio
import json
import os
import sqlite3
import sys
from types import SimpleNamespace

sys.path.insert(0, "/repo")

from fastapi import FastAPI

from backend.app.api.routers.polza_admin import create_polza_admin_router

mode = sys.argv[1]
if mode == "missing":
    os.environ["POLZA_CATALOG_UNIX_SOCKET"] = "/run/izo-polza-catalog/absent.sock"
elif mode == "malformed":
    os.environ["POLZA_CATALOG_UNIX_SOCKET"] = "/run/izo-polza-catalog/malformed.sock"
elif mode == "offline":
    os.environ.pop("POLZA_CATALOG_UNIX_SOCKET", None)

DB = "/tmp/catalog.sqlite"
conn = sqlite3.connect(DB)
conn.execute("CREATE TABLE admin_settings(key TEXT PRIMARY KEY, value_json TEXT, updated_at TEXT)")
conn.execute("CREATE TABLE audit_logs(id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT, after_json TEXT)")
conn.commit()
conn.close()

app = FastAPI()
deps = SimpleNamespace(
    db=lambda: sqlite3.connect(DB),
    require_admin=lambda request: {"internal_user_id": 1},
    record_audit=lambda conn, action, **kwargs: None,
)
app.include_router(create_polza_admin_router(deps), prefix="/api/admin")


async def main():
    import httpx

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://app") as client:
        response = await client.post("/api/admin/polza/catalog/refresh")
        marker = {"mode": mode, "status": response.status_code}
        if response.status_code == 200:
            state = response.json()["catalog"]
            marker["modelCount"] = len(state["rows"])
            marker["revision"] = state["revision"]
            marker["pricedRows"] = sum(1 for row in state["rows"] if row["pricingVerified"])
            marker["fetchedAtSet"] = bool(state["fetchedAt"])
        else:
            marker["detail"] = response.json().get("detail")
    print(json.dumps(marker, sort_keys=True))


asyncio.run(main())
'''


def load_relay(tmp_path: Path):
    script = tmp_path / "polza_catalog_synthetic_relay.py"
    script.write_text(RELAY_SOURCE, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("polza_catalog_synthetic_relay", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_handler(module, packet: bytes, fixture_path: str):
    module.Handler.fixture_path = fixture_path
    output = io.BytesIO()

    class MemoryHandler(module.Handler):
        def setup(self):
            self.rfile = io.BytesIO(packet)
            self.wfile = output

        def finish(self):
            return

    MemoryHandler(None, None, None)
    return output.getvalue()


def test_relay_serves_only_the_one_anonymous_catalog_get(tmp_path):
    module = load_relay(tmp_path)
    fixture = tmp_path / "fixture.json"
    fixture.write_bytes(FIXTURE_BYTES)
    allowed = run_handler(module, b"GET /api/v1/models HTTP/1.1\r\nHost: polza-relay.invalid\r\n\r\n", str(fixture))
    assert allowed.startswith(b"HTTP/1.0 200") and FIXTURE_BYTES in allowed
    health = run_handler(module, b"GET /healthz HTTP/1.1\r\nHost: polza-relay.invalid\r\n\r\n", str(fixture))
    assert health.startswith(b"HTTP/1.0 200")


@pytest.mark.parametrize("packet,denied", [
    (b"GET /api/v1/key HTTP/1.1\r\nHost: h\r\n\r\n", b"403"),          # wrong path
    (b"GET /api/v2/balance HTTP/1.1\r\nHost: h\r\n\r\n", b"403"),      # the authenticated action is not here
    (b"POST /api/v1/models HTTP/1.1\r\nHost: h\r\nContent-Length: 0\r\n\r\n", b"403"),  # wrong method
    (b"PUT /api/v1/models HTTP/1.1\r\nHost: h\r\nContent-Length: 0\r\n\r\n", b"403"),
    (b"DELETE /healthz HTTP/1.1\r\nHost: h\r\nContent-Length: 0\r\n\r\n", b"403"),
    (b"GET /api/v1/models HTTP/1.1\r\nHost: h\r\nAuthorization: Bearer pza_synthetic\r\n\r\n", b"401"),
    (b"GET /api/v1/models HTTP/1.1\r\nHost: h\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n", b"400"),
])
def test_relay_denies_everything_but_the_allowed_get(tmp_path, packet, denied):
    module = load_relay(tmp_path)
    fixture = tmp_path / "fixture.json"
    fixture.write_bytes(b'{"data":[]}')
    response = run_handler(module, packet, str(fixture))
    assert response.split(b" ", 2)[1] == denied
    assert b"synthetic/model-" not in response  # denied requests never receive catalog data


# --- exact synthetic end-to-end: app + relay in Docker, network none ------------


def docker_ready() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        if subprocess.run(["docker", "version"], capture_output=True, timeout=30).returncode:
            return False
        return subprocess.run(
            ["docker", "image", "inspect", DOCKER_IMAGE], capture_output=True, timeout=60
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _run(args: list[str], *, timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def test_docker_network_none_app_plus_relay_over_unix_socket(tmp_path):
    if not docker_ready():
        pytest.skip("Docker or the verified local IZO image is unavailable on this host")
    (tmp_path / "polza_catalog_synthetic_relay.py").write_text(RELAY_SOURCE, encoding="utf-8")
    (tmp_path / "catalog_fixture.json").write_bytes(FIXTURE_BYTES)
    (tmp_path / "app_run.py").write_text(APP_RUN_SOURCE, encoding="utf-8")
    volume = f"izo-polza-catalog-e2e-{os.getpid()}"
    relay_name = f"izo-polza-catalog-relay-{os.getpid()}"
    fixture_mount = str(tmp_path).replace("\\", "/")
    repo_mount = str(REPO_ROOT).replace("\\", "/")

    def app_run(mode: str) -> dict:
        environment = [] if mode == "offline" else ["-e", f"POLZA_CATALOG_UNIX_SOCKET={SOCKET_DIR}/catalog.sock"]
        if mode == "missing":
            environment = ["-e", f"POLZA_CATALOG_UNIX_SOCKET={SOCKET_DIR}/absent.sock"]
        elif mode == "malformed":
            environment = ["-e", f"POLZA_CATALOG_UNIX_SOCKET={SOCKET_DIR}/malformed.sock"]
        result = _run([
            "docker", "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp:size=64m",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--user", "10006:10001",
            "-v", f"{volume}:{SOCKET_DIR}", "-v", f"{repo_mount}:/repo:ro", "-v", f"{fixture_mount}:/fixture:ro",
            *environment, DOCKER_IMAGE, "python", "-B", "/fixture/app_run.py", mode,
        ])
        assert result.returncode == 0, f"app run {mode} failed: {result.stderr[-800:]}"
        return json.loads(result.stdout.strip().splitlines()[-1])

    try:
        assert _run(["docker", "volume", "create", volume]).returncode == 0
        prep = _run([
            "docker", "run", "--rm", "--network", "none", "--user", "0:0",
            "-v", f"{volume}:{SOCKET_DIR}", DOCKER_IMAGE,
            "sh", "-c",
            f"chown 10006:10001 {SOCKET_DIR} && chmod 750 {SOCKET_DIR}"
            " && touch {d}/malformed.sock && chmod 666 {d}/malformed.sock".format(d=SOCKET_DIR),
        ])
        assert prep.returncode == 0, prep.stderr[-400:]
        relay = _run([
            "docker", "run", "-d", "--name", relay_name, "--network", "none", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--user", "10006:10001",
            "-v", f"{volume}:{SOCKET_DIR}", "-v", f"{fixture_mount}:/fixture:ro", DOCKER_IMAGE,
            "python", "-B", "/fixture/polza_catalog_synthetic_relay.py",
            f"{SOCKET_DIR}/catalog.sock", "/fixture/catalog_fixture.json",
        ])
        assert relay.returncode == 0, relay.stderr[-400:]
        ready = False
        for _ in range(60):
            probe = _run([
                "docker", "exec", relay_name, "python", "-c",
                f"import socket;s=socket.socket(socket.AF_UNIX);s.settimeout(1);s.connect('{SOCKET_DIR}/catalog.sock')",
            ])
            if probe.returncode == 0:
                ready = True
                break
            import time
            time.sleep(1)
        assert ready, "synthetic relay never became ready"

        happy = app_run("happy")
        assert happy == {
            "mode": "happy", "status": 200, "modelCount": 387, "revision": 1,
            "pricedRows": 387, "fetchedAtSet": True,
        }, happy
        for mode, code in [
            ("missing", "POLZA_CATALOG_UNREACHABLE"),
            ("malformed", "POLZA_CATALOG_UNREACHABLE"),
            ("offline", "POLZA_CATALOG_OFFLINE"),
        ]:
            marker = app_run(mode)
            assert marker["status"] == 502 and marker["detail"] == code, marker
    finally:
        subprocess.run(["docker", "rm", "-f", relay_name], capture_output=True, timeout=120)
        subprocess.run(["docker", "volume", "rm", volume], capture_output=True, timeout=120)
