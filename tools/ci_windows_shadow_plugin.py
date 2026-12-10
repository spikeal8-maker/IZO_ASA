
"""Selection and execution receipts for isolated pytest shadow workers."""
import collections
import hashlib
import json
import os
from pathlib import Path


def _node(node):
    file, sep, desc = node.partition("::")
    if not sep or not desc:
        raise ValueError("unexpected pytest node identity")
    return file.replace("\\", "/") + sep + desc


class Receipts:
    def __init__(self, path):
        self.path = path
        self.selected = collections.defaultdict(list)
        self.finished = collections.Counter()
        self.seconds = collections.defaultdict(float)
        self.seen = set()

    def pytest_collection_finish(self, session):
        for item in session.items:
            node = _node(item.nodeid)
            file = node.split("::", 1)[0]
            self.selected[file].append(node)

    def pytest_runtest_logreport(self, report):
        if not type(report).__name__.lower().startswith("subtest"):
            self.seconds[_node(report.nodeid).split("::", 1)[0]] += report.duration

    def pytest_runtest_logfinish(self, nodeid, location):
        node = _node(nodeid)
        if node in self.seen:
            raise ValueError("test ran more than once in shadow execution")
        self.seen.add(node)
        self.finished[node.split("::", 1)[0]] += 1

    def pytest_sessionfinish(self, session, exitstatus):
        modules = {}
        selected = set()
        for file, nodes in sorted(self.selected.items()):
            if len(set(nodes)) != len(nodes):
                raise ValueError("test selected more than once")
            selected.update(nodes)
            modules[file] = {
                "selected": len(nodes),
                "finished": self.finished[file],
                "durationSeconds": round(self.seconds[file], 3),
                "selectionSha256": hashlib.sha256("\n".join(sorted(nodes)).encode()).hexdigest(),
            }
        if int(exitstatus) == 0 and selected != self.seen:
            raise ValueError("selected and finished identities differ")
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps({"pytestExitCode": int(exitstatus), "modules": modules}), encoding="utf-8")
        temp.replace(self.path)


def pytest_configure(config):
    path = Path(os.environ["IZO_SHADOW_TEST_RECEIPT"])
    if not path.is_absolute():
        raise ValueError("shadow receipt must be written to the isolated runner directory")
    config.pluginmanager.register(Receipts(path), "izo-shadow-test-receipt")
