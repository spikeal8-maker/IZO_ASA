"""Native ComfyUI compatibility cases for the scoped bridge policy.

Real local fake HTTP only: no GPU, credentials, external hosts or live data.
The fake upstream behaves like a native ComfyUI server without the legacy
FluxKleinOneNode routes (issue #285) and with extra history metadata."""
from __future__ import annotations

import contextlib
import http.client
import importlib.util
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("comfy_bridge_native", ROOT / "ops/docker/dev/comfyui_proxy.py")
proxy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(proxy)

NAMESPACE = "izo-unit-1234567890abcdef"
PID = "12345678-1234-1234-1234-123456789abc"
CLIENT = "onenode-backend-job_20261208_091500_aa11bb22"
PNG = b"\x89PNG\r\n\x1a\ncontrolled-native-test-image"
NATIVE_NODES = ("CLIPLoader", "VAELoader", "UNETLoader", "CLIPTextEncode",
                "ModelSamplingAuraFlow", "EmptyFlux2LatentImage", "KSampler",
                "VAEDecode", "SaveImage")
METADATA_KEYS = ("extra", "count")
APPROVED_CATALOG = {"diffusion_models": [proxy.MODEL], "text_encoders": [proxy.ENCODER],
                    "vaes": [proxy.VAE], "loras": []}
# Which native object_info input field carries each approved asset file.
ASSET_FIELDS = {"UNETLoader": "unet_name", "CLIPLoader": "clip_name", "VAELoader": "vae_name"}
APPROVED_FILES = {"UNETLoader": proxy.MODEL, "CLIPLoader": proxy.ENCODER, "VAELoader": proxy.VAE}


def approved_schemas():
    """Realistic native object_info: loaders expose the approved asset enums.

    ComfyUI reports folder enums as ``input.required.<field>: [[choices], props]``;
    nodes without an asset enum use an empty schema here."""
    schemas = {name: {} for name in NATIVE_NODES}
    for kind, field in ASSET_FIELDS.items():
        schemas[kind] = {"input": {"required": {field: [[APPROVED_FILES[kind]], {}]}}}
    return schemas


@contextlib.contextmanager
def serving(server):
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown(); server.server_close(); thread.join(2)


class NativeUpstream(BaseHTTPRequestHandler):
    """Native ComfyUI: no /flux_klein/* routes, extra metadata in history."""

    def log_message(self, *_):
        pass

    def send_json(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_fake(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.server.calls.append((self.command, self.path, raw))
        if self.path == "/object_info":
            nodes = {name: schema for name, schema in self.server.object_info.items()
                     if name != self.server.missing_node}
            self.send_json(200, nodes)
        elif self.path == "/prompt":
            value = json.loads(raw)
            image = {"filename": "image_00001_.png",
                     "subfolder": NAMESPACE + "\\" + CLIENT, "type": "output",
                     "extra": "private-native-metadata", "count": 1}
            if self.server.mutate_history is not None:
                self.server.mutate_history(image)
            self.server.history = {PID: {"prompt": [0, PID, value["prompt"],
                    {"client_id": value["client_id"]}, ["FK:86"]],
                "outputs": {"FK:86": {"images": [image]}},
                "status": {"status_str": "success", "completed": True, "messages": []}}}
            self.send_json(200, {"prompt_id": PID, "number": 0, "node_errors": {}})
        elif self.path.startswith("/history/"):
            self.send_json(200, self.server.history)
        elif self.path.startswith("/view?"):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(PNG)))
            self.end_headers()
            self.wfile.write(PNG)
        elif self.path.startswith("/flux_klein/"):
            if self.server.legacy_data is not None:
                # A legacy FluxKleinOneNode upstream answers with real data.
                self.send_json(200, self.server.legacy_data)
            else:
                # Native ComfyUI does not implement the legacy custom routes.
                self.send_json(self.server.legacy_status, {"error": "route-not-found"})
        else:
            self.send_json(404, {"error": "route-not-found"})

    do_GET = do_POST = handle_fake


@pytest.fixture
def upstream():
    server = ThreadingHTTPServer(("127.0.0.1", 0), NativeUpstream)
    server.calls, server.history = [], {}
    server.missing_node, server.mutate_history = "", None
    server.legacy_status, server.legacy_data = 404, None
    server.object_info = approved_schemas()
    with serving(server):
        yield server


def bridge(upstream, mode="generate-t2i-4b"):
    # Deliberate in-process fixture injection; production configuration rejects loopback.
    policy = proxy.Policy({"host": "127.0.0.1", "port": upstream.server_port,
                           "namespace": NAMESPACE, "mode": mode})
    return proxy.Server(("127.0.0.1", 0), policy)


def request(server, method, path, body=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)
    data = json.dumps(body).encode() if isinstance(body, dict) else body
    try:
        connection.request(method, path, body=data,
                           headers={"Host": "127.0.0.1:18188", "Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def submission(template):
    return {"prompt": template, "client_id": CLIENT, "extra_data": {"enable_previews": True}}


@pytest.mark.parametrize("mode", ["capabilities", "generate-t2i-4b"])
def test_native_fallback_publishes_only_approved_fixed_responses(upstream, mode):
    with serving(bridge(upstream, mode)) as server:
        status, body = request(server, "GET", "/flux_klein/models")
        assert status == 200 and json.loads(body) == APPROVED_CATALOG
        status, body = request(server, "GET", "/flux_klein/config")
        assert status == 200 and json.loads(body) == {}
        status, body = request(server, "GET", "/flux_klein/workflow_t2i")
        assert status == 200
        template = json.loads(body)
        assert set(template) == set(proxy.GRAPH)
        # The published template must survive the same validation as a submission.
        assert proxy.workflow(template, NAMESPACE, template=True) == template
    assert any(path == "/object_info" for _, path, _ in upstream.calls)


def test_native_template_round_trips_through_prompt_history_and_view(upstream):
    with serving(bridge(upstream)) as server:
        status, body = request(server, "GET", "/flux_klein/workflow_t2i")
        assert status == 200
        template = json.loads(body)
        status, body = request(server, "POST", "/prompt", submission(template))
        assert status == 200 and json.loads(body)["prompt_id"] == PID
        forwarded = json.loads(upstream.calls[-1][2])
        assert forwarded["client_id"] == NAMESPACE + ":" + CLIENT
        assert forwarded["prompt"]["FK:86"]["inputs"]["filename_prefix"] == NAMESPACE + "/" + CLIENT + "/image"
        status, body = request(server, "GET", "/history/" + PID)
        assert status == 200
        row = json.loads(body)[PID]
        assert set(row) == {"outputs", "status"}
        images = row["outputs"]["FK:86"]["images"]
        assert images == [{"filename": "image_00001_.png",
                           "subfolder": NAMESPACE + "/" + CLIENT, "type": "output"}]
        assert b"private-native-metadata" not in body and b'"extra"' not in body and b'"count"' not in body
        status, body = request(server, "GET", "/view?" + urlencode(images[0]))
        assert status == 200 and body == PNG


@pytest.mark.parametrize("missing", NATIVE_NODES)
def test_native_fallback_denied_when_any_required_node_missing(upstream, missing):
    upstream.missing_node = missing
    with serving(bridge(upstream)) as server:
        for path in ("/flux_klein/models", "/flux_klein/config", "/flux_klein/workflow_t2i"):
            status, body = request(server, "GET", path)
            assert status == 502 and json.loads(body)["error"] == "COMFY_NATIVE_UNSUPPORTED"
            assert proxy.MODEL.encode() not in body and b"safetensors" not in body


@pytest.mark.parametrize("kind", sorted(ASSET_FIELDS))
def test_native_fallback_denied_when_approved_asset_missing_from_enum(upstream, kind):
    """Contract: node names alone are not enough — the exact approved asset
    file must appear in the native object_info input enum (asset-aware
    staging runtime parity). Otherwise the fixed catalog would advertise a
    file the server does not have."""
    field = ASSET_FIELDS[kind]
    upstream.object_info[kind] = {"input": {"required": {field: [["other-model.safetensors"], {}]}}}
    with serving(bridge(upstream)) as server:
        for path in ("/flux_klein/models", "/flux_klein/config", "/flux_klein/workflow_t2i"):
            status, body = request(server, "GET", path)
            assert status == 502 and json.loads(body)["error"] == "COMFY_NATIVE_UNSUPPORTED"
            assert b"safetensors" not in body and b'"loras"' not in body


@pytest.mark.parametrize("kind", sorted(ASSET_FIELDS))
@pytest.mark.parametrize("variant", ["no-input", "enum-not-a-list", "field-absent"])
def test_native_fallback_denied_when_asset_enum_missing_or_invalid(upstream, kind, variant):
    field = ASSET_FIELDS[kind]
    if variant == "no-input":
        schema = {}  # No input schema at all.
    elif variant == "enum-not-a-list":
        schema = {"input": {"required": {field: "not-a-list"}}}  # Not a [choices, props] pair.
    else:
        schema = {"input": {"required": {"some_other_field": [[], {}]}}}  # Approved field absent.
    upstream.object_info[kind] = schema
    with serving(bridge(upstream)) as server:
        status, body = request(server, "GET", "/flux_klein/models")
        assert status == 502 and json.loads(body)["error"] == "COMFY_NATIVE_UNSUPPORTED"
        assert b"safetensors" not in body


@pytest.mark.parametrize("kind", sorted(ASSET_FIELDS))
def test_native_fallback_denied_when_asset_enum_is_empty(upstream, kind):
    """An empty folder enum means the approved file is absent, not unknown."""
    field = ASSET_FIELDS[kind]
    upstream.object_info[kind] = {"input": {"required": {field: [[], {}]}}}
    with serving(bridge(upstream)) as server:
        status, body = request(server, "GET", "/flux_klein/models")
        assert status == 502 and json.loads(body)["error"] == "COMFY_NATIVE_UNSUPPORTED"


def test_native_fallback_accepts_asset_beyond_approved_in_larger_enum(upstream):
    """Extra sibling files in the enum are tolerated; the approved name is
    matched exactly, not by prefix or alias."""
    for kind, field in ASSET_FIELDS.items():
        upstream.object_info[kind] = {"input": {"required": {
            field: [[APPROVED_FILES[kind], "unrelated-other.safetensors"], {}]}}}
    with serving(bridge(upstream)) as server:
        status, body = request(server, "GET", "/flux_klein/models")
        assert status == 200 and json.loads(body) == APPROVED_CATALOG


def test_native_fallback_accepts_deployed_one_element_loader_enums(upstream):
    for kind, field in ASSET_FIELDS.items():
        upstream.object_info[kind] = {"input": {"required": {field: [[APPROVED_FILES[kind]]]}}}
    with serving(bridge(upstream)) as server:
        for path in ("/flux_klein/models", "/flux_klein/config", "/flux_klein/workflow_t2i"):
            status, body = request(server, "GET", path)
            assert status == 200
            if path == "/flux_klein/models":
                assert json.loads(body) == APPROVED_CATALOG


@pytest.mark.parametrize("shape", ["alias", "bad-metadata", "third-slot"])
def test_native_fallback_does_not_relax_exact_assets_or_enum_shape(upstream, shape):
    kind = "UNETLoader"
    field = ASSET_FIELDS[kind]
    approved = APPROVED_FILES[kind]
    entries = {"alias": [["nested/" + approved]], "bad-metadata": [[approved], "invalid"],
               "third-slot": [[approved], {}, {}]}
    upstream.object_info[kind] = {"input": {"required": {field: entries[shape]}}}
    with serving(bridge(upstream)) as server:
        status, body = request(server, "GET", "/flux_klein/models")
        assert status == 502 and json.loads(body)["error"] == "COMFY_NATIVE_UNSUPPORTED"


def test_native_fallback_only_triggers_on_upstream_404(upstream):
    upstream.legacy_status = 500
    with serving(bridge(upstream)) as server:
        status, body = request(server, "GET", "/flux_klein/models")
        assert status == 502 and json.loads(body)["error"] == "COMFY_UPSTREAM_STATUS"
        assert b"safetensors" not in body


def test_history_metadata_does_not_weaken_ownership_controls(upstream):
    mutations = {
        "filename": lambda image: image.update(filename="private.png"),
        "type": lambda image: image.update(type="input"),
        "subfolder": lambda image: image.update(subfolder="foreign"),
    }
    for name, mutate in mutations.items():
        upstream.history, upstream.mutate_history = {}, mutate
        with serving(bridge(upstream)) as server:
            status, _ = request(server, "POST", "/prompt", submission(proxy.native_template()))
            assert status == 200
            status, body = request(server, "GET", "/history/" + PID)
            assert status == 403 and b"private-native-metadata" not in body
    # A duplicated image record stays denied even with harmless extra metadata.
    upstream.history = {}
    upstream.mutate_history = lambda image: image.update(extra="private-native-metadata")
    with serving(bridge(upstream)) as server:
        assert request(server, "POST", "/prompt", submission(proxy.native_template()))[0] == 200
        upstream.history[PID]["outputs"]["FK:86"]["images"] *= 2
        status, body = request(server, "GET", "/history/" + PID)
        assert status == 403 and b"private-native-metadata" not in body


def test_legacy_upstream_data_still_preferred_over_fallback(upstream):
    upstream.legacy_data = {"diffusion_models": [proxy.MODEL, "foreign9b.safetensors"],
                            "text_encoders": [proxy.ENCODER], "vaes": [proxy.VAE],
                            "loras": ["foreign.safetensors"]}
    with serving(bridge(upstream)) as server:
        status, body = request(server, "GET", "/flux_klein/models")
        assert status == 200 and json.loads(body) == APPROVED_CATALOG
        assert b"foreign" not in body


def test_unapproved_legacy_route_never_reaches_upstream(upstream):
    with serving(bridge(upstream)) as server:
        assert request(server, "GET", "/flux_klein/workflow_edit")[0] >= 400
        assert request(server, "POST", "/upload/image", {})[0] >= 400
    assert not upstream.calls


def test_native_object_info_shares_absolute_deadline_and_cancels_own_timer(monkeypatch):
    """Fallback and handler connections share one absolute deadline and own watchdog; deterministic fakes, no network."""
    made, timers = [], []

    class FakeConnection:
        def __init__(self, host, port, timeout=None):
            self.original, self.peer = socket.socketpair()
            self.timeout, self.sock, self.connected, self.closed = timeout, self.original, False, False
            made.append(self)
        def connect(self):
            self.connected = True
        def request(self, *args, **kwargs):
            pass
        def getresponse(self):
            headers = {"Content-Type": "application/json", "Content-Encoding": None}
            return type("R", (), {"status": 200,
                                  "getheader": lambda _s, n, default="": headers.get(n, default),
                                  "read": lambda _s, _size: b'{"UNETLoader": {}}'})()
        def close(self):
            self.closed = True
            self.sock.close()
            self.peer.close()

    class FakeTimer:
        def __init__(self, delay, func, args=(), **kwargs):
            self.delay, self.func, self.args, self.cancelled = delay, func, args, False
            timers.append(self)
        def start(self):
            pass
        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(http.client, "HTTPConnection", FakeConnection)
    monkeypatch.setattr(threading, "Timer", FakeTimer)
    deadline = proxy.time.monotonic() + 5
    assert proxy.native_object_info({"host": "h", "port": 1}, deadline) == {"UNETLoader": {}}
    connection, timer = made[0], timers[0]
    assert connection.connected and connection.closed
    assert isinstance(connection.sock, proxy.DeadlineSocket) and connection.sock.deadline == deadline
    assert timer.func is proxy.close_socket and timer.args == (connection.sock,)
    assert 0 < timer.delay <= 5 and timer.cancelled

    # A setup failure after the watchdog exists must still release both itself.
    def no_start(self):
        raise RuntimeError("thread start failed")
    monkeypatch.setattr(FakeTimer, "start", no_start)
    with pytest.raises(RuntimeError):
        proxy.bounded_upstream({"host": "h", "port": 1}, deadline)
    connection, timer = made[1], timers[1]
    assert connection.closed and timer.cancelled and connection.sock.fileno() == -1


def test_deadline_socket_bounds_every_operation_against_one_clock(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(proxy.time, "monotonic", lambda: clock[0])
    original, peer = socket.socketpair()
    with peer:
        client = proxy.DeadlineSocket(original, clock[0] + 5)
        peer.sendall(b"abcd")
        buffer = bytearray(4)
        client.recv_into(buffer)
        assert 0 < client.gettimeout() <= proxy.IDLE_TIMEOUT
        clock[0] += 5
        with pytest.raises(TimeoutError):
            client.recv_into(buffer)
        with pytest.raises(TimeoutError):
            client.sendall(b"x")
        client.close()