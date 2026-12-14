"""Closed-candidate proof: real HTTP auth, IZO SQLite, Unix sidecar, ledger and gallery."""
import asyncio
from contextlib import contextmanager
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace

from fastapi.testclient import TestClient
from PIL import Image
import pytest

import main
from app.api.routers import polza_nano25_owner_ingress as ingress
from app.integrations.polza_media import PolzaNano25PrivateTransport
from app.services import generation_worker, polza_image_runtime as worker
from app.services.polza_image_quote import NANO_BANANA_ID, image_policy_key, published_image_policy
from ops.docker.dev import polza_nano25_dedicated_relay as relay
from test_generation_protection import temp_db  # noqa: F401
from test_polza_image_runtime import png
from test_polza_nano25_dedicated_relay import _ID, _media
from test_polza_nano25_owner_ingress import _USER, _api, _request, plan  # noqa: F401


@pytest.mark.skipif(os.name != "posix", reason="real dedicated Unix socket")
def test_closed_admin_job_through_private_relay_restart_native_receipt_and_gallery(plan, monkeypatch, tmp_path):
    activation, authenticated = plan
    fake_key = "pza_" + "isolated-nano-release-fixture"
    auth_header = "Bearer " + fake_key
    approval = relay.Approval(activation.job_id, activation.cap_rub, sha256(activation.prompt.encode()).hexdigest(),
                              sha256(auth_header.encode()).hexdigest(), activation.expires_at)
    def saved_policy():
        with main.db() as conn:
            row = conn.execute("SELECT value_json,updated_at FROM admin_settings WHERE key=?",
                               (image_policy_key(NANO_BANANA_ID),)).fetchone()
            with pytest.raises(ValueError, match="POLZA_IMAGE_DISABLED"):
                published_image_policy(conn, model_id=NANO_BANANA_ID)
            assert json.loads(row[0])["enabled"] is False
        return tuple(row)

    before = saved_policy()
    remote_calls, funds_checks = [], []
    socket_db = tmp_path/"durable-sidecar.sqlite"
    data = png((1024,1024))

    def upstream(**req):
        remote_calls.append(req["method"])
        if req["method"] == "POST":
            body = json.loads(req["body"], parse_float=Decimal)
            assert req["authorization"] == auth_header and req["expires"] == activation.expires_at
            assert body["input"] == {"prompt":activation.prompt,"aspect_ratio":"1:1"}
            assert body["provider"] == {"only":["mie"],"allow_fallbacks":False,"require_parameters":True,
                                        "max_price":{"image":Decimal("2.90"),"request":Decimal("2.90")}}
            return _media("pending")
        if req["method"] == "GET":
            assert req["target"] == "/api/v1/media/" + _ID and req["authorization"] == auth_header
            return _media("completed")
        assert req == {"method":"ASSET","target":"/f/signed.png?token=fixture"}
        return relay.wire.Wire(200,"image/png",data)

    async def read_only_funds(key):
        assert key == fake_key
        funds_checks.append(True)
        return {"verified":True,"keyUsageRub":{"limit_remaining":None},
                "balanceRub":{"amount":"2.90","available":"2.90"}}

    state = SimpleNamespace()
    async def available(cap):
        await ingress.require_nano25_ready(state, lambda:fake_key, cap)

    app, _, wakes = _api(activation, availability=available)
    monkeypatch.setattr(ingress, "check_polza_key", read_only_funds)
    monkeypatch.setattr(main.OPENROUTER_SECRET_STORE, "get", lambda name: fake_key if name == "polza_api_key" else "")
    monkeypatch.setattr(worker, "requeue", lambda *_:None)
    monkeypatch.setattr(main, "jobs", {})
    monkeypatch.setattr(main, "images", {})
    monkeypatch.setattr(main, "_worker_gallery_quota", lambda *_:{"gallery_full":False})
    monkeypatch.setattr(main, "optimize_gallery_storage_for_user", lambda *a, **kw:None)
    monkeypatch.setattr(main, "record_event_log", lambda *a, **kw:None)

    async def process(job):
        await generation_worker.process_generation_job(
            activation.job_id, job, main.GenerateRequest(**job["request"]), main._generation_worker_runtime(),
            started_at=main.time.perf_counter(),
        )

    with TemporaryDirectory(prefix="nz-rel-") as folder:
        address = Path(folder)/"relay.sock"
        monkeypatch.setattr(PolzaNano25PrivateTransport, "_socket", str(address))
        monkeypatch.setenv(PolzaNano25PrivateTransport._socket_env, str(address))

        @contextmanager
        def serving():
            with relay.UnixServer(str(address), relay.Handler) as server:
                server.nano25 = relay.AttemptRelay(approval,socket_db,upstream=upstream)
                thread = Thread(target=server.serve_forever,daemon=True)
                thread.start()
                try:
                    yield
                finally:
                    server.shutdown()
                    thread.join(timeout=4)
                    assert not thread.is_alive()
            address.unlink()

        with serving():
            initial = _request(app, authenticated["session_token"])
            assert initial.status_code == 201, initial.text
            assert not remote_calls and len(funds_checks) == 1
            assert _request(app, authenticated["session_token"]).status_code == 200
            [job] = wakes
            asyncio.run(process(job))
            assert remote_calls == ["POST"]
        with main.db() as conn:
            [recovered] = main.generation_recovery.resumable_polza_images(conn)
        assert recovered["id"] == activation.job_id and recovered["tokenCost"] == 10

        with serving():
            asyncio.run(process(recovered))
        assert remote_calls == ["POST","GET","GET","GET","ASSET"]

    done = main.get_persisted_job_response(activation.job_id, _USER)
    assert done["status"] == "completed" and done["tokenCost"] == 10
    assert (done["width"],done["height"],Decimal(done["polzaCostRub"])) == (1024,1024,Decimal("2.45"))
    response = TestClient(main.app).get(done["resultUrl"], headers={
        "Cookie":f"{main.TRUSTED_SESSION_COOKIE_NAME}={authenticated['session_token']}",
    })
    assert response.status_code == 200
    with Image.open(BytesIO(response.content)) as image:
        assert image.format == "PNG" and image.size == (1024,1024)
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM images WHERE user_id=? AND job_id=?",
                            (_USER,activation.job_id)).fetchone()[0] == 1
        [charge] = conn.execute("SELECT delta,meta_json FROM token_ledger WHERE user_id=?",(_USER,)).fetchall()
        ledger = json.loads(charge[1])
        assert charge[0] == -10 and ledger["polzaImageDispatchV1"]["actual_rub"] == "2.45"
        assert conn.execute("SELECT COUNT(*) FROM audit_logs WHERE entity_id=?",(activation.job_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM generation_refunds WHERE job_id=?",
                            (activation.job_id,)).fetchone()[0] == 0
    assert auth_header.encode() not in socket_db.read_bytes()
    assert saved_policy() == before
