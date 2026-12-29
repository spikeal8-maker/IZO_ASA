"""Explicit Free chat publication with a fixture-only gateway and disposable SQLite."""
from contextlib import closing
from types import SimpleNamespace

from fastapi.testclient import TestClient

import test_polza_text_route as chat
from app.api.routers.polza_admin import create_polza_admin_router
from app.integrations import polza


def test_free_chat_is_opt_in_metered_and_revocable(tmp_path, monkeypatch):
    monkeypatch.setattr(polza.socket, "AF_UNIX", 1, raising=False)
    monkeypatch.setenv(polza.POLZA_PRIVATE_SOCK_ENV, str(tmp_path / "fixture-only.sock"))
    monkeypatch.setenv("POLZA_CHAT_RELAY_MODELS", "openai/gpt-4o")
    path = tmp_path / "free.sqlite3"
    chat._database(path)
    chat._seed_polza_setup(path)
    db = chat._connect(path)
    with closing(db()) as conn, conn:
        conn.execute("UPDATE users SET plan='free',token_balance=0 WHERE id='user-1'")
    fake = chat._FakePolzaState()
    app = chat._app(chat._deps(path, fake_state=fake))
    audit = []
    deps = SimpleNamespace(db=db, require_admin=lambda _: {"internal_user_id": "fixture-admin"},
                           record_audit=lambda *args, **kw: audit.append(kw["after"]))
    app.include_router(create_polza_admin_router(deps), prefix="/api/admin")
    retail = "/api/admin/polza/retail"
    url = "/api/phone/chat"
    model = chat.POLZA_MODEL_ID

    def select(client, plans):
        data = client.get(retail).json()["retail"]
        entry = {**data["rows"][model], "plans": plans}
        saved = client.put(retail, json={"revision": data["revision"], "modelId": model, "entry": entry})
        assert saved.status_code == 200 and saved.json()["retail"]["rows"][model] == entry
        assert audit[-1]["plans"] == plans

    def available(client):
        data = client.get(url + "/models").json()
        assert data["plan"] == "free" and data["defaultModel"] != model
        return next(row["available"] for row in data["models"] if row["id"] == model)

    with TestClient(app) as client:
        assert available(client) is False
        assert client.post(url, json=chat._payload("free-locked-1")).status_code == 400
        select(client, ["free", "mini"])
        assert available(client) is True
        assert client.post(url, json=chat._payload("free-zero-2")).status_code == 402
        assert fake.send_count == 0
        with closing(db()) as conn, conn:
            assert conn.execute("SELECT COUNT(*) FROM token_ledger").fetchone()[0] == 0
            conn.execute("UPDATE users SET token_balance=100 WHERE id='user-1'")
        body = chat._payload("free-enabled-3", thread_id="abcdef12")
        first = client.post(url, json=body)
        assert first.status_code == 200 and first.json()["chargedTokens"] == 0.010
        assert client.post(url, json=body).json() == first.json()
        select(client, ["mini"])
        assert available(client) is False
        assert client.post(url, json=chat._payload("free-revoked-4")).status_code == 400
    assert fake.send_count == 1
    with closing(db()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM token_ledger WHERE reason='chat'").fetchone()[0] == 1
