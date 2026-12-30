"""The server's end of the bridge: find or start FreeCAD, then send it requests.

Connecting tries, in order: a running FreeCAD that has the bridge, launching the FreeCAD
window, and headless FreeCAD. ``Config.mode`` narrows that to ``gui`` or ``headless``.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
from pathlib import Path

from ..util.result import ToolError
from . import launcher, protocol

logger = logging.getLogger(__name__)

#: Settings the operations read, sent when connecting (and again when they change).
SETTINGS = ("precision", "max_entities", "allow_execute_python", "parts_library", "gmsh_path")


class BridgeError(ToolError):
    """An error reported by FreeCAD, or by the link to it."""


class FreeCADSession:
    def __init__(self, config):
        self.config = config
        self._sock: socket.socket | None = None
        self._lock = threading.RLock()
        self._process = None
        self.app: dict | None = None  # what the connected FreeCAD said about itself
        self.state: dict | None = None  # the document state after the last request

    # -- connecting --------------------------------------------------------------

    @property
    def root(self) -> Path:
        return protocol.state_root(self.config.state_dir or None)

    def connected(self) -> bool:
        return self._sock is not None

    def ensure(self, launch: bool | None = None) -> dict:
        """Connect if needed. Returns the FreeCAD's description plus ``launched``."""
        with self._lock:
            if self._sock is not None:
                return {**self.app, "launched": False}
            refusal = self._join_running()
            if self._sock is not None:
                return {**self.app, "launched": False}
            if refusal is not None:
                raise refusal
            if not (self.config.auto_launch if launch is None else launch):
                raise ToolError(
                    "NOT_CONNECTED",
                    "No running FreeCAD has the MCP bridge.",
                    hint="Start FreeCAD with the FreeCAD MCP add-on (freecad-mcp install adds it), "
                    "or allow launching.",
                )
            self._launch()
            return {**self.app, "launched": True}

    def _wanted(self, record: dict) -> bool:
        mode = self.config.mode
        return mode == "auto" or (mode == "gui") == bool(record.get("gui"))

    def _join_running(self) -> ToolError | None:
        refusal = None
        for record in protocol.discover(self.root):
            if not self._wanted(record):
                continue
            try:
                self._open(record)
                return None
            except ToolError as exc:
                refusal = exc
            except OSError as exc:
                logger.info("bridge of pid %s did not answer: %s", record.get("pid"), exc)
        return refusal

    def _open(self, record: dict) -> None:
        sock = socket.create_connection(("127.0.0.1", int(record["port"])), timeout=10.0)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            protocol.send(
                sock,
                {
                    "token": record["token"],
                    "protocol": protocol.PROTOCOL_VERSION,
                    "settings": {
                        **{name: getattr(self.config, name) for name in SETTINGS},
                        "working_dir": os.getcwd(),
                    },
                },
            )
            hello = protocol.receive(sock)
            if not hello.get("ok"):
                raise _to_error(hello.get("error") or {})
        except BaseException:
            sock.close()
            raise
        self._sock, self.app, self.state = sock, dict(hello["result"]), None

    def _launch(self) -> None:
        exe = launcher.find_freecad(self.config.exe_path)
        if exe is None:
            raise ToolError(
                "FREECAD_NOT_FOUND",
                "FreeCAD was not found on this machine.",
                hint="Install FreeCAD 1.0 or later from freecad.org, or set FREECAD_MCP_EXE to its executable.",
            )
        attempts = {"auto": (True, False), "gui": (True,), "headless": (False,)}[self.config.mode]
        reason = ""
        for gui in attempts:
            if gui and not launcher.has_display():
                reason = "this machine has no display"
                continue
            path = exe if gui else launcher.find_command_line(exe)
            if path is None:
                reason = "freecadcmd was not found next to FreeCAD"
                continue
            reason = self._start(path, gui) or ""
            if not reason:
                return
        raise ToolError(
            "FREECAD_LAUNCH_FAILED",
            f"FreeCAD could not be started: {reason}.",
            hint=f"See {self.root / 'freecad.log'}. Starting FreeCAD by hand with the add-on also works.",
        )

    def _start(self, path: Path, gui: bool) -> str | None:
        """Launch and wait for the bridge. Returns why it failed, or ``None``."""
        process = launcher.launch(path, gui=gui, log_path=self.root / "freecad.log")
        deadline = time.monotonic() + self.config.startup_timeout
        while time.monotonic() < deadline:
            record = next((r for r in protocol.discover(self.root) if r["pid"] == process.pid), None)
            if record is not None:
                self._open(record)
                self._process = process
                return None
            if process.poll() is not None:
                return f"{path.name} exited with code {process.returncode} before it was ready"
            time.sleep(0.2)
        return f"{path.name} (pid {process.pid}) was not ready after {self.config.startup_timeout:.0f} s"

    # -- requests ------------------------------------------------------------------

    def request(self, method: str, params: dict | None = None, timeout: float | None = None):
        """Send one request and return its result, raising the error FreeCAD reports."""
        limit = float(timeout or self.config.call_timeout)
        with self._lock:
            self.ensure()
            sock = self._sock
            try:
                sock.settimeout(limit + 15.0)  # the host answers its own timeout first
                protocol.send(sock, {"method": method, "params": params or {}, "timeout": limit})
                response = protocol.receive(sock)
            except (OSError, ValueError) as exc:
                self._drop()
                raise ToolError(
                    "FREECAD_DISCONNECTED",
                    f"The connection to FreeCAD was lost during this request: {exc}.",
                    hint="FreeCAD may have closed or crashed. Call connect_freecad, then check the model "
                    "before repeating the operation.",
                ) from None
            if "state" in response:
                self.state = response["state"]
        if response.get("ok"):
            return response.get("result")
        raise _to_error(response.get("error") or {})

    def call(
        self, target: str, args: tuple = (), kwargs: dict | None = None, timeout: float | None = None
    ) -> dict:
        """Run one operation from :data:`freecad_mcp.cad.table.OPERATIONS`."""
        return self.request(
            "call",
            {"target": target, "args": [encode(a) for a in args], "kwargs": encode(dict(kwargs or {}))},
            timeout,
        )

    def status(self) -> dict:
        """Whether FreeCAD is busy; answers even while an operation runs."""
        record = next(
            (r for r in protocol.discover(self.root) if self.app and r["pid"] == self.app["pid"]), None
        )
        if record is None:
            return {"connected": False}
        with socket.create_connection(("127.0.0.1", record["port"]), timeout=5.0) as sock:
            protocol.send(sock, {"token": record["token"], "protocol": protocol.PROTOCOL_VERSION})
            protocol.receive(sock)
            protocol.send(sock, {"method": "status"})
            return protocol.receive(sock)["result"]

    def _drop(self) -> None:
        if self._sock is not None:
            self._sock.close()
        self._sock, self.app, self.state = None, None, None

    def shutdown(self) -> None:
        """Disconnect. FreeCAD keeps running; a headless one exits by itself once idle."""
        with self._lock:
            self._drop()


def _to_error(error: dict) -> ToolError:
    return BridgeError(
        str(error.get("code", "UNEXPECTED_ERROR")),
        str(error.get("message", "FreeCAD reported an error without a message.")),
        str(error.get("hint", "")),
        error.get("details"),
    )


def encode(value):
    """Arguments as JSON: converters by their default unit, everything else as is."""
    from ..util.units import UnitConverter

    if isinstance(value, UnitConverter):
        return {"$converter": value.default.value}
    if isinstance(value, dict):
        return {str(k): encode(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [encode(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    return value


class Operations:
    """``documents.save_document(SESSION, path)`` on the server becomes a bridge call."""

    def __init__(self, session: FreeCADSession, module: str):
        self._session, self._module = session, module

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)

        def call(_session, *args, timeout: float | None = None, **kwargs):
            return self._session.call(f"{self._module}.{name}", args, kwargs, timeout)

        return call
