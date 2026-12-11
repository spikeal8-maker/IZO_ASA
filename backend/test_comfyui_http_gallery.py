"""TEST-COMFY-HTTP-GALLERY-001: authenticated generation → durable gallery over real HTTP.

Prior coverage patched send_to_comfyui (gallery tests) or stopped at /view (native
compat tests). This file drives the real route/worker/send_to_comfyui/download/
history/persist logic against one ephemeral 127.0.0.1 ComfyUI fixture serving a
deterministic valid PNG. The mock-image fallback is disabled and a sentinel fails
the test if synthetic bytes would ever be produced.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from test_support.browser_origin import BROWSER_ORIGIN

PROMPT_ID = "12345678-1234-1234-1234-123456789abc"
OUTPUT_NODE = "FK:86"
OUTPUT_IMAGE = {"filename": "image_00001_.png", "subfolder": "", "type": "output"}
NATIVE_NODES = (
    "CLIPLoader", "VAELoader", "UNETLoader", "CLIPTextEncode",
    "ModelSamplingAuraFlow", "EmptyFlux2LatentImage", "KSampler",
    "VAEDecode", "SaveImage",
)
MODEL_CATALOG = {
    "diffusion_models": ["flux-2-klein-4b-fp8.safetensors"],
    "text_encoders": ["qwen_3_4b.safetensors"],
    "vaes": ["flux2-vae.safetensors"],
    "loras": [],
}
T2I_WORKFLOW = {"3": {"class_type": "KSampler", "inputs": {"seed": 0}}, "9": {"class_type": "SaveImage"}}
JOB_TIMEOUT_SECONDS = 20.0


def deterministic_png() -> bytes:
    """One valid, deterministic PNG whose pixels differ from any mock image."""
    image = Image.new("RGB", (64, 64))
    for x in range(64):
        for y in range(64):
            image.putpixel((x, y), ((x * 4) % 256, (y * 4) % 256, (x * y) % 256))
    buffer = BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


PNG_BYTES = deterministic_png()


def image_bytes_equal(left: bytes, right: bytes) -> bool:
    """True when both payloads decode to the same valid PNG pixels.

    The worker persists the downloaded image through save_gallery_original, a
    lossless PNG re-encode (thumbnail + optimize), so byte streams may differ
    while the actual image content must not.
    """
    try:
        with Image.open(BytesIO(left)) as first, Image.open(BytesIO(right)) as second:
            assert first.format == second.format == "PNG"
            first.load()
            second.load()
    except Exception:
        return False
    return first.size == second.size and first.tobytes() == second.tobytes()


class FixtureState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls: list[str] = []
        self.last_prompt: dict[str, Any] | None = None
        self.history_served = 0
        self.view_served = 0
        self.view_mode = "ok"  # ok | failure


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args: Any) -> None:  # keep test output clean
        pass

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 (http.server interface)
        path = self.path.split("?", 1)[0]
        with self.server.state.lock:  # type: ignore[attr-defined]
            self.server.state.calls.append(f"GET {path}")  # type: ignore[attr-defined]
            view_mode = self.server.state.view_mode  # type: ignore[attr-defined]
        if path == "/object_info":
            self._send_json(200, {node: {} for node in NATIVE_NODES})
        elif path == "/flux_klein/models":
            self._send_json(200, MODEL_CATALOG)
        elif path == "/flux_klein/workflow_t2i":
            self._send_json(200, T2I_WORKFLOW)
        elif path.startswith("/history/"):
            with self.server.state.lock:  # type: ignore[attr-defined]
                self.server.state.history_served += 1  # type: ignore[attr-defined]
            history = {
                PROMPT_ID: {
                    "outputs": {OUTPUT_NODE: {"images": [dict(OUTPUT_IMAGE)]}},
                    "status": {"status_str": "success", "completed": True, "messages": []},
                },
            }
            self._send_json(200, history)
        elif path == "/view":
            with self.server.state.lock:  # type: ignore[attr-defined]
                self.server.state.view_served += 1  # type: ignore[attr-defined]
            if view_mode == "failure":
                self._send_json(500, {"error": "controlled view failure"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(PNG_BYTES)))
            self.end_headers()
            self.wfile.write(PNG_BYTES)
        else:
            self._send_json(404, {"error": "route-not-found"})

    def do_POST(self) -> None:  # noqa: N802 (http.server interface)
        path = self.path.split("?", 1)[0]
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with self.server.state.lock:  # type: ignore[attr-defined]
            self.server.state.calls.append(f"POST {path}")  # type: ignore[attr-defined]
            if path == "/prompt":
                self.server.state.last_prompt = json.loads(raw)  # type: ignore[attr-defined]
        if path == "/prompt":
            self._send_json(200, {"prompt_id": PROMPT_ID, "number": 0, "node_errors": {}})
        elif path == "/interrupt":
            self._send_json(200, {"ok": True})
        else:
            self._send_json(404, {"error": "route-not-found"})


@pytest.fixture
def comfyui_server():
    state = FixtureState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    server.state = state  # type: ignore[attr-defined]
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    """Throwaway SQLite/media plus a trusted web user session (same contract as
    test_api.py) and the loopback-only ComfyUI configuration for this package."""
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "http_gallery.sqlite3")
    monkeypatch.setattr(main, "TRUSTED_COOKIE_SECURE", False)
    monkeypatch.setattr(main, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(main, "TELEGRAM_WEBHOOK_SECRET", "")
    monkeypatch.setattr(main, "MAX_BOT_TOKEN", "")
    monkeypatch.setattr(main, "MAX_WEBHOOK_SECRET", "")
    monkeypatch.setattr(main, "BOT_UPDATES_MODE", "disabled")
    monkeypatch.setattr(main, "BOT_MODE", "disabled")
    monkeypatch.setattr(main, "MAX_UPDATES_MODE", "disabled")
    # The legitimate local ComfyUI route for this test-only package: loopback URL,
    # required (no silent unavailability) and no mock fallback. Production security
    # itself is unchanged.
    monkeypatch.setattr(main, "COMFYUI_MOCK_FALLBACK", False)
    monkeypatch.setattr(main, "COMFYUI_REQUIRED", True)
    monkeypatch.setattr(main, "COMFYUI_IMAGE_TIMEOUT_SECONDS", 15)
    monkeypatch.setattr(main, "COMFYUI_HISTORY_REQUEST_TIMEOUT_SECONDS", 5)
    # No real watchdog restart request file is ever created by this test.
    monkeypatch.setattr(main, "COMFYUI_WATCHDOG_REQUEST_PATH", tmp_path / "watchdog-request.json")
    monkeypatch.setattr(main.COMFYUI_RECOVERY_GATE, "request_path", main.COMFYUI_WATCHDOG_REQUEST_PATH)
    monkeypatch.setattr(main.COMFYUI_RECOVERY_GATE, "blocked", False)
    # Sentinel: any synthetic mock image would be a product/test failure, never
    # an acceptable fallback on this authenticated HTTP route.
    def mock_sentinel(req, job_id):  # pragma: no cover - must never run
        raise AssertionError("mock_image must not be used on the HTTP gallery route")

    monkeypatch.setattr(main, "mock_image", mock_sentinel)
    main.init_db()
    monkeypatch.setattr(main, "jobs", {})
    monkeypatch.setattr(main, "images", {})
    monkeypatch.setattr(main, "queue", asyncio.Queue())
    monkeypatch.setattr(main, "worker_started", False)
    now = "2026-01-01T00:00:00+00:00"
    with main.db() as conn:
        conn.execute(
            "INSERT INTO users (id, internal_user_id, language, role, token_balance, created_at, last_login_at)"
            " VALUES (?, ?, 'ru', 'user', 100000, ?, ?)",
            ("web_httpgallery", "iuid-http-gallery", now, now),
        )
        conn.execute(
            "INSERT INTO auth_identities (id, internal_user_id, legacy_user_id, provider, provider_user_id, linked_at)"
            " VALUES (?, ?, ?, 'web_email', 'http-gallery@local', ?)",
            ("id-http-gallery", "iuid-http-gallery", "web_httpgallery", now),
        )
    session = main.create_auth_session("iuid-http-gallery", "web_httpgallery", provider="web_email", platform="web_desktop")
    isolated_db.session = dict(session)  # type: ignore[attr-defined]
    yield
    del isolated_db.session  # type: ignore[attr-defined]


def authed_client() -> TestClient:
    client = TestClient(main.app)
    client.cookies.set(main.TRUSTED_SESSION_COOKIE_NAME, isolated_db.session["session_token"])  # type: ignore[attr-defined]
    client.headers.update({"X-OneNode-User": "web_httpgallery", **BROWSER_ORIGIN})
    return client


def wait_for_terminal_job(client: TestClient, job_id: str) -> dict:
    deadline = time.monotonic() + JOB_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200, response.text
        payload = response.json()
        if payload["status"] in {"completed", "failed", "cancelled"}:
            return payload
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish before timeout")


def generate_text_to_image(client: TestClient, prompt: str) -> dict:
    created = client.post(
        "/api/generate",
        json={
            "mode": "text_to_image",
            "provider": "comfyui",
            "prompt": prompt,
            "width": 704,
            "height": 704,
        },
    )
    assert created.status_code == 200, created.text
    return created.json()


# The worker is driven through the real in-process queue: entering the TestClient
# lifespan starts main.worker(), which consumes generation_queue with the real
# worker runtime and the real send_to_comfyui HTTP path.

def test_http_generation_persists_durable_gallery_record_with_matching_view_pixels(comfyui_server) -> None:
    state, base_url = comfyui_server
    monkeypatch_base = main.COMFYUI_BASE_URL
    main.COMFYUI_BASE_URL = base_url
    try:
        with authed_client() as client:
            created = generate_text_to_image(client, "HTTP gallery proof")
            final = wait_for_terminal_job(client, created["id"])
            assert final["status"] == "completed", final
            assert final["progress"] == 100
            image_id = final["resultImageId"]
            assert image_id, final
            result_url = final["resultUrl"]
            assert result_url.split("?", 1)[0].endswith(".png")

            # The gallery record must be durable: an independent, DB-backed GET on
            # the normal authenticated surface returns the same record.
            detail = client.get(f"/api/gallery/{image_id}")
            assert detail.status_code == 200
            detail_body = detail.json()
            assert detail_body["id"] == image_id
            assert detail_body["comfyuiPromptId"] == PROMPT_ID
            assert detail_body["promptOriginal"] == "HTTP gallery proof"
            assert detail_body["url"].split("?", 1)[0] == result_url.split("?", 1)[0]

            # The media bytes served for this record must be the image /view
            # delivered over HTTP (the worker stores a lossless PNG re-encode,
            # so pixels — not the raw stream — are the contract).
            media = client.get(result_url)
            assert media.status_code == 200
            assert media.headers["content-type"].startswith("image/")
            media_bytes = media.content
    finally:
        main.COMFYUI_BASE_URL = monkeypatch_base

    # The worker persists the downloaded image through save_gallery_original, a
    # lossless PNG re-encode (thumbnail + optimize), so byte streams may differ
    # while the actual image content must not.
    assert image_bytes_equal(media_bytes, PNG_BYTES), (
        "persisted gallery image does not match the bytes /view served"
    )
    assert media_bytes.startswith(b"\x89PNG")
    # One prompt submission, one history poll round, one /view fetch; no retry loop.
    assert state.calls.count("POST /prompt") == 1, state.calls
    assert state.last_prompt is not None
    assert state.last_prompt["prompt"]["3"]["class_type"] == "KSampler"
    assert state.history_served == 1, state.calls
    assert state.view_served == 1, state.calls
    assert state.calls.index("POST /prompt") < state.calls.index(f"GET /history/{PROMPT_ID}") < state.calls.index("GET /view")
    # The synthetic mock image path never ran (sentinel would have raised).
    assert not list(main.MEDIA.glob("*mock*"))


def test_view_failure_fails_job_without_gallery_record_or_synthetic_image(comfyui_server) -> None:
    state, base_url = comfyui_server
    state.view_mode = "failure"
    monkeypatch_base = main.COMFYUI_BASE_URL
    main.COMFYUI_BASE_URL = base_url
    try:
        with authed_client() as client:
            created = generate_text_to_image(client, "controlled view failure")
            final = wait_for_terminal_job(client, created["id"])
            job_id = created["id"]
            gallery = client.get("/api/gallery")
            assert gallery.status_code == 200
            gallery_items = gallery.json()
    finally:
        main.COMFYUI_BASE_URL = monkeypatch_base

    assert final["status"] == "failed", final
    assert final.get("resultImageId") is None
    assert state.view_served >= 1, state.calls
    assert gallery_items == []
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM images").fetchone()[0] == 0
        job_row = conn.execute("SELECT status, result_image_id FROM jobs WHERE id = ?", (job_id,)).fetchone()
    assert job_row["status"] == "failed"
    assert job_row["result_image_id"] is None
    # No synthetic mock image was written either (sentinel would have raised).
    assert not list(main.MEDIA.glob("*.png"))
