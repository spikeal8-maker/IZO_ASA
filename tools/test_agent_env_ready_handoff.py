"""Contract: publishing READY transfers ownership of diagnostic cleanup."""
import json
from types import SimpleNamespace

import pytest

from tools.agent_system import env_lifecycle as lifecycle


def test_holder_does_no_filesystem_work_after_publishing_ready(tmp_path, monkeypatch):
    startup = tmp_path / "lease-startup-case.json"
    diag = lifecycle._startup_diagnostic_path(startup)
    touched, closed, replies = [], [], []
    ready = False

    def write(path, text):
        nonlocal ready
        if ready:
            raise PermissionError("test: Windows sharing failure after READY")
        path.write_text(text, encoding="utf-8")
        touched.append(path)
        if path == startup and json.loads(text).get("status") == "READY":
            ready = True

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def settimeout(self, _timeout):
            return

        def recv(self, _size):
            return b"STOP lease package proof\n"

        def sendall(self, reply):
            replies.append(reply)

    class Listener:
        def __init__(self, port):
            self.port = port

        def accept(self):
            assert ready
            return Connection(), None

        def close(self):
            closed.append(self.port)

    monkeypatch.setattr(lifecycle, "atomic_write_text", write)
    monkeypatch.setattr(lifecycle, "_load_environment_identity_from_resolved_repo",
                        lambda *_a, **_kw: SimpleNamespace(package_id="package"))
    monkeypatch.setattr(lifecycle, "_control_proof", lambda *_a: "proof")
    monkeypatch.setattr(lifecycle, "_exclusive_socket", Listener)
    monkeypatch.setattr(lifecycle.select, "select", lambda sockets, *_a: (sockets[:1], [], []))
    assert lifecycle._holder(tmp_path, "package", "lease", 12101, 12102, startup) == 0
    assert touched[-1] == startup and diag.is_file()
    assert replies == [b"STOPPING lease package\n"]
    assert closed == [12101, 12102]

    process = SimpleNamespace(pid=lifecycle.os.getpid(),
                              poll=lambda: pytest.fail("already published ready"))
    assert lifecycle._wait_startup(process, startup)["status"] == "READY"
    assert not diag.exists()
