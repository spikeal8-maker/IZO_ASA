
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import socketserver
import threading

import httpx
import pytest


def load_relay():
    path = Path(__file__).resolve().parents[1] / "ops/docker/dev/polza_asr_relay.py"
    spec = spec_from_file_location("polza_asr_relay_fixture", path)
    result = module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


relay = load_relay()


def wire(*, model="ai-sage/gigaam-v3", lang="ru", additional=None):
    form = {"model": model, "language": lang}
    wav = b"RIFF" + b"\x00" * 4 + b"WAVE" + b"0" * 40
    files = [("file", ("recording.wav", wav, "audio/wav"))]
    if additional:
        files += additional
    r = httpx.Request("POST", f"http://{relay.WIRE_HOST}{relay.PATH}", data=form, files=files)
    return r.read(), r.headers["content-type"]


def test_exact_multipart_allowed():
    body, media = wire()
    approved = relay.permitted_models("ai-sage/gigaam-v3,openai/whisper-large-v3-turbo")
    parsed = relay.parse_multipart(body, media, approved)
    assert parsed[:2] == ("ai-sage/gigaam-v3", "ru")
    rebuilt_type, rebuilt = relay.canonical_multipart(*parsed)
    assert rebuilt != body
    assert relay.parse_multipart(rebuilt, rebuilt_type, approved) == parsed


@pytest.mark.parametrize("configured", ["", "*", "ai-sage/gigaam-v3,ai-sage/gigaam-v3", "unlisted/id"])
def test_allowlist_fail_closed(configured):
    with pytest.raises(ValueError, match="CONFIGURATION_INVALID"):
        relay.permitted_models(configured)


def test_disallowed_request_never_authenticates_upstream():
    approved = relay.permitted_models("ai-sage/gigaam-v3")
    with pytest.raises(PermissionError, match="MODEL_NOT_ALLOWED"):
        relay.parse_multipart(*wire(model="openai/whisper-large-v3-turbo"), approved)
    for body, media in (wire(lang="unsupported"), wire(additional=[("model", (None, "ai-sage/gigaam-v3"))])):
        with pytest.raises(ValueError, match="INVALID_FIELD"):
            relay.parse_multipart(body, media, approved)


def test_exact_tls_post_and_only_transcript_returned(monkeypatch):
    hits = []
    class Reply:
        status = 200
        chunks = iter((b'{"text":" synthetic transcript ","usage":{"secret":"not returned"}}', b""))
        def read1(self, maximum):
            return next(self.chunks)
        def getheader(self, name, default):
            return default
    class Connection:
        sock = None
        def __init__(self, host, port, timeout, context):
            assert host == "polza.ai" and port == 443 and timeout == 5
            assert context.check_hostname and context.verify_mode == relay.ssl.CERT_REQUIRED
        def request(self, method, path, *, body, headers):
            hits.append((method, path))
            assert headers["Authorization"] == "Bearer pza_synthetic_only"
            assert headers["Accept-Encoding"] == "identity"
        def getresponse(self):
            return Reply()
        def close(self):
            pass
    monkeypatch.setattr(relay.http.client, "HTTPSConnection", Connection)
    body, media = wire()
    status, payload = relay.fetch_upstream("Bearer pza_synthetic_only", media, body)
    assert (status, payload) == (200, b'{"text": "synthetic transcript"}')
    assert hits == [("POST", "/api/v1/audio/transcriptions")]


@pytest.mark.skipif(not hasattr(socketserver, "UnixStreamServer"), reason="POSIX Unix fixture")
def test_private_socket_does_not_forward_bad_or_unknown_operation(monkeypatch):
    # Shorten a possibly deep test directory because POSIX sun_path is bounded.
    import os
    import tempfile
    hits = []
    def fake(auth, content_type, body):
        assert auth == "Bearer pza_synthetic_only"
        assert relay.parse_multipart(body, content_type, relay.MODELS)[:2] == ("ai-sage/gigaam-v3", "ru")
        hits.append((content_type, body))
        return 200, b'{"text":"fixture only"}'
    monkeypatch.setattr(relay, "fetch_upstream", fake)
    with tempfile.TemporaryDirectory(prefix="pa-", dir="/tmp") as directory:
        path = os.path.join(directory, "s")
        with socketserver.UnixStreamServer(path, relay.Handler) as test_server:
            test_server.allowed_models = relay.permitted_models("ai-sage/gigaam-v3")
            thread = threading.Thread(target=test_server.serve_forever, daemon=True)
            thread.start()
            try:
                raw, media = wire()
                headers = {"Content-Type": media, "Authorization": "Bearer pza_synthetic_only"}
                with httpx.Client(transport=httpx.HTTPTransport(uds=path), timeout=3) as client:
                    base = f"http://{relay.WIRE_HOST}"
                    assert client.get(base + "/healthz").json() == {"ok": True}
                    assert client.get(base + "/api/v1/models").status_code != 200
                    assert client.post(base + "/api/v1/chat/completions", content=raw, headers=headers).status_code == 404
                    unlisted, media2 = wire(model="openai/whisper-large-v3-turbo")
                    assert client.post(base + relay.PATH, content=unlisted, headers={**headers, "Content-Type": media2}).status_code == 403
                    assert not hits
                    result = client.post(base + relay.PATH, content=raw, headers=headers)
                    assert result.status_code == 200 and result.json() == {"text": "fixture only"}
                    assert len(hits) == 1 and hits[0][1] != raw
            finally:
                test_server.shutdown()
                thread.join(timeout=3)


@pytest.mark.skipif(not hasattr(socketserver, "UnixStreamServer"), reason="POSIX Unix fixture")
def test_restart_removes_only_stale_owned_socket(monkeypatch):
    import os
    import socket
    import tempfile
    monkeypatch.setattr(relay, "RELAY_UID", os.getuid())
    monkeypatch.setattr(relay, "APP_GID", os.getgid())
    with tempfile.TemporaryDirectory(prefix="pa-", dir="/tmp") as directory:
        parent = Path(directory)
        path = parent / "s"
        target = parent / "other"
        target.write_text("unchanged", encoding="utf-8")
        path.symlink_to(target)
        with pytest.raises(ValueError, match="SOCKET_UNEXPECTED"):
            relay._remove_stale_socket(path)
        assert path.is_symlink() and target.read_text(encoding="utf-8") == "unchanged"
        path.unlink()
        with socket.socket(socket.AF_UNIX) as active:
            active.bind(str(path))
            active.listen(2)
            path.chmod(0o660)
            with pytest.raises(ValueError, match="SOCKET_IN_USE"):
                relay._remove_stale_socket(path)
            assert path.is_socket()
        relay._remove_stale_socket(path)
        assert not path.exists()
        with relay._socket_lifetime_lock(parent):
            with pytest.raises(BlockingIOError):
                with relay._socket_lifetime_lock(parent):
                    pytest.fail("another relay acquired the same socket lock")
