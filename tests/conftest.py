"""Shared test configuration.

Offline tests need no FreeCAD. Tests marked ``live`` start their own FreeCAD in a throwaway
profile, and only with ``FREECAD_MCP_LIVE=1``, so nobody's own FreeCAD is ever driven by accident.
"""

from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))

#: Any FreeCAD a test starts, on purpose or by mistake, uses this profile and never the user's own.
SANDBOX = Path(tempfile.mkdtemp(prefix="freecad-mcp-tests-"))
atexit.register(shutil.rmtree, SANDBOX, ignore_errors=True)
for name, folder in (("FREECAD_USER_HOME", "profile"), ("FREECAD_MCP_STATE_DIR", "state")):
    (SANDBOX / folder).mkdir()
    os.environ[name] = str(SANDBOX / folder)

LIVE = os.environ.get("FREECAD_MCP_LIVE", "").strip().lower() in {"1", "true", "yes"}


def pytest_collection_modifyitems(config, items):
    installed: bool | None = None
    for item in items:
        if item.get_closest_marker("live") is None:
            continue
        if not LIVE:
            item.add_marker(pytest.mark.skip(reason="live FreeCAD test; set FREECAD_MCP_LIVE=1"))
            continue
        if installed is None:
            from freecad_mcp.bridge.launcher import find_freecad
            from freecad_mcp.config import load_config

            installed = find_freecad(load_config().exe_path) is not None
        if not installed:
            item.add_marker(pytest.mark.skip(reason="needs a FreeCAD installation"))


@pytest.fixture(autouse=True)
def _offline_tests_never_start_freecad(request, monkeypatch):
    if request.node.get_closest_marker("live"):
        return
    from freecad_mcp.bridge import launcher
    from freecad_mcp.installer import addon

    def refuse(*_args, **_kwargs):
        raise AssertionError("an offline test tried to start FreeCAD")

    monkeypatch.setattr(launcher, "launch", refuse)
    monkeypatch.setattr(addon, "user_data", refuse)
