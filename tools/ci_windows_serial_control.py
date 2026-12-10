"""Unpartitioned test evidence for the isolated serial control, not a required check."""
import os
from pathlib import Path

import pytest

from tools.ci_windows_gate_plugin import GateEvidence
from tools.ci_windows_partition import node_id


class SerialEvidence(GateEvidence):
    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items):
        self.universe = tuple(node_id(item.nodeid) for item in items)
        self.assignments = {1: self.universe}


def pytest_configure(config):
    report = Path(os.environ["IZO_SERIAL_RECEIPT"])
    profile = Path(os.environ["IZO_SERIAL_PROFILE"])
    if not report.is_absolute() or report.exists() or not profile.is_absolute():
        raise pytest.UsageError("invalid serial control receipt directory")
    config.pluginmanager.register(SerialEvidence(report, profile, 1), "izo-serial-control-evidence")
