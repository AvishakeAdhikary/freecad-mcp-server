"""The bridge: framing, tokens, versions, timeouts and errors, over a real local socket.

The host runs in this process with a plain function in place of FreeCAD.
"""

from __future__ import annotations

import json
import os
import socket
import threading

import pytest

from freecad_mcp.bridge import protocol
from freecad_mcp.bridge.client import FreeCADSession, Operations, encode
from freecad_mcp.bridge.host import Host
from freecad_mcp.config import Config
from freecad_mcp.util.result import ToolError
from freecad_mcp.util.units import UnitConverter


class Bridge:
    """A host whose main thread is a worker thread of the test."""

    def __init__(self):
        self.seen: list[tuple[str, dict, dict]] = []
        self.release = threading.Event()
        self.started = threading.Event()
        self.host = Host(self.dispatch, gui=False, info={"freecad_version": "1.1.0"})
        self.record = self.host.start()
        self.thread = threading.Thread(target=self.main, daemon=True)
        self.thread.start()

    def main(self):
        while not self.host.stopping.is_set():
            self.host.run_next(block=0.05)

    def dispatch(self, method, params, settings):
        self.seen.append((method, params, settings))
        if method == "slow":
            self.started.set()
            self.release.wait(10)
        if method == "refuse":
            raise ToolError("FEATURE_FAILED", "No.", hint="Try it differently.", details={"a": 1})
        if method == "crash":
            raise ValueError("boom")
        return {"ok": True, "result": {"echo": params}, "state": {"active": {"title": "Part"}}}

    def stop(self):
        self.release.set()
        self.host.stop()
        self.thread.join(5)


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("FREECAD_MCP_STATE_DIR", str(tmp_path / "executions"))
    found = Bridge()
    yield found
    found.stop()


@pytest.fixture
def session(bridge, tmp_path):
    made = FreeCADSession(Config(log_file="", state_dir=str(tmp_path / "executions"), auto_launch=False))
    yield made
    made.shutdown()


def test_a_running_freecad_is_joined_without_launching(session):
    info = session.ensure()
    assert info["launched"] is False
    assert info["freecad_version"] == "1.1.0"
    assert info["pid"] == os.getpid()


def test_requests_carry_settings_and_bring_the_document_state_back(session, bridge):
    assert session.request("any", {"x": [1, "ü"]}) == {"echo": {"x": [1, "ü"]}}
    assert session.state["active"]["title"] == "Part"
    assert bridge.seen[0][2]["precision"] == session.config.precision


def test_errors_keep_their_code_hint_and_details(session):
    with pytest.raises(ToolError) as refused:
        session.request("refuse")
    assert (refused.value.code, refused.value.hint) == ("FEATURE_FAILED", "Try it differently.")
    assert refused.value.details == {"a": 1}
    with pytest.raises(ToolError) as crashed:
        session.request("crash")
    assert crashed.value.code == "UNEXPECTED_ERROR"
    assert "boom" in crashed.value.message
    assert session.request("still_alive")


def test_a_running_request_that_times_out_is_reported_as_running(session, bridge):
    with pytest.raises(ToolError) as exc:
        session.request("slow", timeout=0.2)
    assert exc.value.code == "TASK_RUNNING"
    assert session.status()["running"]["method"] == "slow"  # answers while busy


def test_a_queued_request_that_times_out_is_cancelled(session, bridge, tmp_path):
    waiting = threading.Thread(target=lambda: pytest.raises(ToolError, session.request, "slow", timeout=0.2))
    waiting.start()
    assert bridge.started.wait(5)
    waiting.join(5)
    with pytest.raises(ToolError) as exc:
        session.request("later", timeout=0.2)
    assert exc.value.code == "TIMEOUT"
    bridge.release.set()
    session.request("after")
    assert [m for m, _, _ in bridge.seen] == ["slow", "after"]  # "later" never ran


def test_no_running_freecad_and_no_launching(tmp_path):
    session = FreeCADSession(Config(log_file="", state_dir=str(tmp_path / "x" / "y"), auto_launch=False))
    with pytest.raises(ToolError) as exc:
        session.ensure()
    assert exc.value.code == "NOT_CONNECTED"


@pytest.mark.parametrize(
    ("change", "code"),
    [({"token": "wrong"}, "BRIDGE_REFUSED"), ({"protocol": 999}, "BRIDGE_VERSION_MISMATCH")],
)
def test_strangers_and_old_versions_are_refused(bridge, change, code):
    hello = {"token": bridge.record["token"], "protocol": protocol.PROTOCOL_VERSION, **change}
    with socket.create_connection(("127.0.0.1", bridge.record["port"]), timeout=5) as sock:
        protocol.send(sock, hello)
        assert protocol.receive(sock)["error"]["code"] == code
    assert not bridge.seen


def test_bridge_files_of_dead_processes_are_ignored_and_removed(tmp_path):
    folder = protocol.bridges_dir(tmp_path)
    folder.mkdir(parents=True)
    dead = folder / "999999999.json"
    dead.write_text(json.dumps({"pid": 999999999, "port": 1}), encoding="utf-8")
    (folder / "junk.json").write_text("{", encoding="utf-8")
    assert protocol.discover(tmp_path) == []
    assert not dead.exists()


def test_operations_become_bridge_calls(session, bridge):
    Operations(session, "features").extrude_feature(session, UnitConverter("in"), depth=2, faces=(1, 2))
    method, params, _ = bridge.seen[-1]
    assert method == "call"
    assert params == {
        "target": "features.extrude_feature",
        "args": [{"$converter": "in"}],
        "kwargs": {"depth": 2, "faces": [1, 2]},
    }


def test_encode_leaves_plain_values_alone():
    assert encode({"a": (1, None, "x")}) == {"a": [1, None, "x"]}
