"""Live tests: one FreeCAD, started by the tests in a throwaway profile, driven through the tools.

``FREECAD_MCP_LIVE=1 uv run pytest -m live`` runs them headless; add ``FREECAD_MCP_MODE=gui`` for
the window. Sheet metal and fasteners need their add-ons: point ``FREECAD_MCP_TEST_PROFILE`` at a
FreeCAD profile that has them (never your own), else those tests are skipped.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("FREECAD_MCP_MODE", "headless")
os.environ.setdefault("FREECAD_MCP_MEMORY_GUARD", "0")  # the results must not depend on the machine
LIBRARY = Path(os.environ["FREECAD_MCP_STATE_DIR"]).parent / "library"  # in the sandbox of tests/conftest.py
LIBRARY.mkdir(exist_ok=True)
os.environ["FREECAD_MCP_PARTS_LIBRARY"] = str(LIBRARY)
if os.environ.get("FREECAD_MCP_TEST_PROFILE"):
    os.environ["FREECAD_USER_HOME"] = os.environ["FREECAD_MCP_TEST_PROFILE"]

ROOT = Path(__file__).resolve().parents[2]


class Client:
    """Calls tools by name and unpacks their answers. ``pictures`` holds the last images."""

    def __init__(self):
        self.pictures: list[bytes] = []

    def __call__(self, tool: str, **arguments) -> dict:
        from freecad_mcp.runtime import TOOLS

        answer, self.pictures = TOOLS[tool](arguments)
        json.dumps(answer, default=str)  # every answer must survive the trip to the client
        return answer

    def ok(self, tool: str, **arguments) -> dict:
        answer = self(tool, **arguments)
        assert answer.get("ok"), answer
        return answer.get("data", answer)

    def plan(self, text, **options) -> dict:
        answer = self("execute_cad_plan", plan=text, **options)
        assert answer.get("status") == "done", json.dumps(answer, indent=1)
        return answer


@pytest.fixture(scope="session")
def freecad():
    import freecad_mcp.server  # noqa: F401 - registers the tools
    from freecad_mcp.runtime import SESSION

    SESSION.ensure(launch=True)
    process = SESSION._process
    yield SESSION
    SESSION.shutdown()
    if process is not None:  # the one these tests started
        process.terminate()
        process.wait(20)


@pytest.fixture(scope="session")
def client(freecad):
    return Client()


@pytest.fixture
def cad(client):
    yield client
    client("close_document", close_all=True)


@pytest.fixture
def addon(cad):
    """``addon("sheetmetal")`` skips the test when that add-on is not in the test profile."""

    def need(name: str) -> None:
        if not cad.ok("get_freecad_info")["capabilities"].get(name):
            pytest.skip(f"the {name} add-on is not in FREECAD_MCP_TEST_PROFILE")

    return need
