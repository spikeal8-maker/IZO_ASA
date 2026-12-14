from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json

import httpx
import pytest

from app.integrations.polza_media import NANO_BANANA_MODEL, PolzaNano25PrivateTransport
from app.services import polza_image_runtime as runtime
from app.services.polza_catalog import save_refreshed
from app.services.polza_image_dispatch import MARKER
from app.services.polza_image_quote import NANO_BANANA_ID
from app.services.polza_nano25_worker_policy import GRANT, bind_owner_admission
from ops.docker.dev.polza_nano25_media_policy import allow_artifact, validate_nano25_post
from test_polza_image_dispatch import admitted  # noqa: F401
from test_polza_image_runtime import job, png  # noqa: F401

_ID = "aig_nano_fixture"
_OWNER = dict(internal_user_id="internal-owner", legacy_user_id="u1", session_id="real-owner-session")
_COST = Decimal("2.90")


@pytest.fixture
def ready_job(job, monkeypatch):
    _, connect = job
    monkeypatch.setenv("IZO_POLZA_NANO25_OWNER_ENABLED", "1")
    monkeypatch.setenv("IZO_POLZA_NANO25_INTERNAL_OWNER", "internal-owner")
    monkeypatch.setenv("IZO_POLZA_NANO25_JOB_ID", "job_1")
    monkeypatch.setenv("IZO_POLZA_NANO25_APPROVED_RUB", "2.90")
    now = datetime.now(timezone.utc)
    row = dict(id=NANO_BANANA_ID, upstreamId=NANO_BANANA_MODEL, modelType="image",
               currency="RUB", provider="polza", pricingConditional=False,
               quotedUnits=[{"unit": "per_request", "amount": "2.90"}])
    with connect() as c:
        c.executescript("""
            ALTER TABLE users ADD COLUMN internal_user_id TEXT;
            ALTER TABLE users ADD COLUMN role TEXT;
            ALTER TABLE users ADD COLUMN banned INTEGER DEFAULT 0;
            UPDATE users SET internal_user_id='internal-owner',role='admin' WHERE id='u1';
            CREATE TABLE auth_sessions (id TEXT PRIMARY KEY, internal_user_id TEXT, legacy_user_id TEXT,
                                        expires_at TEXT, revoked_at TEXT);
            CREATE TABLE admin_settings(key TEXT PRIMARY KEY,value_json TEXT,updated_at TEXT);
        """)
        c.execute("INSERT INTO auth_sessions VALUES ('real-owner-session','internal-owner','u1',?,NULL)",
                  ((now + timedelta(minutes=10)).isoformat(),))
        snap = save_refreshed(c, [row], now=now.isoformat())
        c.execute("""UPDATE token_ledger SET meta_json=json_set(meta_json,
                  '$.billing.model_id',?, '$.billing.quote_rub','2.9',
                  '$.billing.catalog_revision',?, '$.billing.observed_at',?) WHERE id='l1'""",
                  (NANO_BANANA_ID, snap["revision"], snap["fetchedAt"]))
    return connect, row


def _bind(connect, **kw):
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        bind_owner_admission(c, **(dict(trusted_admin=_OWNER, job_id="job_1", user_id="u1", prompt="Green") | kw))


def _runner(monkeypatch, connect, tmp_path, handler):
    import asyncio

    class Private(PolzaNano25PrivateTransport):
        def __init__(self, *, api_key, quote_rub):
            assert (api_key, quote_rub) == ("fixture_only", _COST)
            self._quote_rub, self._origin, self._headers = quote_rub, self._relay_origin, {}
            self._transport = httpx.MockTransport(handler)

        async def ready(self):
            return True

    monkeypatch.setattr(runtime, "PolzaNano25PrivateTransport", Private)

    def save(image, stem):
        path = tmp_path / (stem + ".png")
        image.save(path)
        return path

    def thumb(path):
        return path

    def run(prompt="Green"):
        return asyncio.run(runtime.advance_from_app(connect, lambda: "fixture_only", save, thumb,
                                                    "job_1", "u1", prompt))
    return run


def _read(connect):
    with connect() as c:
        rows = c.execute("SELECT meta_json FROM token_ledger").fetchall()
    assert len(rows) == 1
    return json.loads(rows[0][0])


def _wire(state, usage=None):
    response = dict(id=_ID, object="media.generation", model=NANO_BANANA_MODEL, status=state)
    if state == "completed":
        response.update(data=[{"url": "https://s3.polza.ai/f/local-fixture"}], usage=usage)
    return response


@pytest.mark.parametrize("problem", [None, "missing_units", "bad_units", "no_rub", "over", "lost_ack"])
def test_actual_image_worker_nano_private_wire_at_most_once_and_exact_receipt(ready_job, monkeypatch, tmp_path, problem):
    connect, _ = ready_job
    calls = []
    usage = {"cost_rub": "2.45", "output_units": 1}
    if problem == "missing_units":
        del usage["output_units"]
    elif problem == "bad_units":
        usage["output_units"] = 2
    elif problem == "no_rub":
        usage["cost"] = usage.pop("cost_rub")
    elif problem == "over":
        usage["cost_rub"] = "3.10"

    def upstream(req):
        assert req.url.host == "polza-nano25-relay.invalid"
        calls.append((req.method, req.url.path))
        if req.method == "POST":
            validate_nano25_post(req.content, approved_rub=_COST)
            assert _read(connect)[MARKER]["state"] == "dispatching"
            if problem == "lost_ack":
                raise httpx.ReadTimeout("synthetic")
            return httpx.Response(201, json=_wire("processing"))
        if req.url.path == "/api/v1/media/" + _ID:
            return httpx.Response(status_code=200, json=_wire("completed", usage=usage))
        assert req.url.path == "/artifact/" + _ID and problem is None
        assert _read(connect)[MARKER]["actual_rub"] == "2.45"
        return httpx.Response(200, content=png(), headers={"content-type": "image/png"})

    run = _runner(monkeypatch, connect, tmp_path, upstream)
    assert run().status == "hold" and not calls and MARKER not in _read(connect)
    _bind(connect)
    assert run("tampered prompt").status == "hold" and not calls
    assert run().status == ("hold" if problem == "lost_ack" else "awaiting_provider")
    done = run()
    if problem == "lost_ack":
        assert done.status == "hold" and _read(connect)[MARKER]["state"] == "unknown"
    elif problem == "over":
        assert done.status == "receipt_review" and _read(connect)[MARKER]["actual_rub"] == "3.1"
    elif problem:
        assert done.status == "awaiting_provider" and _read(connect)[MARKER]["state"] == "submitted"
    else:
        assert done.status == "ready" and done.files.image_path.is_file()
        assert done.cost_rub == Decimal("2.45")
        allow_artifact(_wire("completed", usage), known_id=_ID, approved_rub=_COST)
    assert sum(method == "POST" for method, _ in calls) == 1
    if problem:
        assert all(not path.startswith("/artifact/") for _, path in calls)


@pytest.mark.parametrize("cause", ["expired", "expired_session", "revoked", "stale_quote", "wrong_account", "wrong_job", "wrong_amount", "disabled"])
def test_owner_grant_closed_before_first_submit(ready_job, monkeypatch, tmp_path, cause):
    connect, row = ready_job
    with pytest.raises(PermissionError):
        _bind(connect, trusted_admin=_OWNER | {"session_id": "another-session"})
    _bind(connect)
    with pytest.raises(PermissionError):
        _bind(connect)
    with connect() as c:
        if cause == "expired":
            c.execute("UPDATE token_ledger SET meta_json=json_set(meta_json,?,?)",
                      ("$." + GRANT + ".expires", (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()))
        elif cause == "expired_session":
            c.execute("UPDATE auth_sessions SET expires_at=?", ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),))
        elif cause == "revoked":
            c.execute("UPDATE auth_sessions SET revoked_at=?", (datetime.now(timezone.utc).isoformat(),))
        elif cause == "stale_quote":
            save_refreshed(c, [row], now=datetime.now(timezone.utc).isoformat())
        elif cause == "wrong_account":
            monkeypatch.setenv("IZO_POLZA_NANO25_INTERNAL_OWNER", "else")
        elif cause == "wrong_job":
            monkeypatch.setenv("IZO_POLZA_NANO25_JOB_ID", "job_2")
        elif cause == "wrong_amount":
            monkeypatch.setenv("IZO_POLZA_NANO25_APPROVED_RUB", "4.00")
        elif cause == "disabled":
            monkeypatch.delenv("IZO_POLZA_NANO25_OWNER_ENABLED")
    run = _runner(monkeypatch, connect, tmp_path, lambda _: pytest.fail("must not reach supplier"))
    assert run().status == "hold"
    assert GRANT in _read(connect) and MARKER not in _read(connect)


def test_worker_real_unix_socket_gateway(ready_job, monkeypatch, tmp_path):
    import asyncio
    from http.server import BaseHTTPRequestHandler
    import os
    import socketserver
    from tempfile import TemporaryDirectory
    from threading import Thread

    if os.name != "posix":
        pytest.skip("requires Unix stream sockets")
    connect, _ = ready_job
    _bind(connect)
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, code, value, kind="application/json"):
            data = value if type(value) is bytes else json.dumps(value).encode("ascii")
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            calls.append((self.command, self.path))
            assert self.headers["Host"] == "polza-nano25-relay.invalid"
            assert self.path == "/api/v1/media"
            validate_nano25_post(self.rfile.read(int(self.headers["Content-Length"])), approved_rub=_COST)
            self.respond(201, _wire("pending"))

        def do_GET(self):
            calls.append((self.command, self.path))
            if self.path == "/readyz":
                return self.respond(204, b"")
            receipt = _wire("completed", {"cost_rub": "2.45", "output_units": 1})
            if self.path == "/api/v1/media/" + _ID:
                return self.respond(200, receipt)
            assert self.path == "/artifact/" + _ID
            allow_artifact(receipt, known_id=_ID, approved_rub=_COST)
            self.respond(200, png(), kind="image/png")

    def save(image, stem):
        path = tmp_path / (stem + ".png")
        image.save(path)
        return path

    with TemporaryDirectory(prefix="nz-") as private:
        uds = private + "/proof.sock"
        monkeypatch.setattr(PolzaNano25PrivateTransport, "_socket", uds)
        monkeypatch.setenv(PolzaNano25PrivateTransport._socket_env, uds)
        with socketserver.UnixStreamServer(uds, Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            def step():
                return asyncio.run(runtime.advance_from_app(connect, lambda: "pza_" + "fixture-only-valid", save,
                                                            lambda p: p, "job_1", "u1", "Green"))
            try:
                assert step().status == "awaiting_provider"
                result = step()
                assert result.status == "ready" and result.files.image_path.is_file()
                assert _read(connect)[MARKER]["actual_rub"] == "2.45"
            finally:
                server.shutdown()
                thread.join(timeout=3)
    media = "/api/v1/media/" + _ID
    assert calls == [("GET", "/readyz"), ("POST", "/api/v1/media"), ("GET", "/readyz"),
                     ("GET", media), ("GET", media), ("GET", "/artifact/" + _ID)]
