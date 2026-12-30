"""The bridge host: runs inside FreeCAD and executes requests on its main thread.

One thread accepts connections and one thread per client reads requests; neither
touches FreeCAD. Requests go through a queue to the main thread:

* with a window, a queued Qt signal wakes the event loop, so FreeCAD stays usable and
  the user's own work and ours never overlap;
* headless, :func:`serve_forever` is the main loop.

A request that times out while still queued is cancelled and safe to repeat. One that
times out while running keeps running (nothing can interrupt the geometry kernel); it is
reported as ``TASK_RUNNING`` and never re-sent.
"""

from __future__ import annotations

import itertools
import os
import queue
import secrets
import socket
import threading
import time
import traceback

from . import protocol

QUEUED, RUNNING, FINISHED, CANCELLED = "queued", "running", "finished", "cancelled"
#: How long a request waits for the user to release a mouse button.
_MOUSE_PATIENCE = 5.0
#: A headless FreeCAD whose owner and clients are gone exits after this long.
_ORPHAN_SECONDS = 60.0


class Task:
    def __init__(self, method: str, params: dict, settings: dict):
        self.method = method
        self.params = params
        self.settings = settings
        self.state = QUEUED
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.response: dict = {}
        self.created = time.monotonic()
        self.started: float | None = None

    def begin(self) -> bool:
        with self.lock:
            if self.state != QUEUED:
                return False
            self.state, self.started = RUNNING, time.monotonic()
            return True

    def cancel(self) -> bool:
        """Cancel a task that has not started; ``False`` when it is already running."""
        with self.lock:
            if self.state != QUEUED:
                return False
            self.state = CANCELLED
            return True

    def finish(self, response: dict) -> None:
        self.response, self.state = response, FINISHED
        self.done.set()


class Host:
    """Accepts clients and hands their requests to the main thread."""

    def __init__(self, dispatch, *, gui: bool, info: dict, owner_pid: int | None = None):
        self._dispatch = dispatch
        self.gui = gui
        self.info = info
        self.owner_pid = owner_pid
        self.token = secrets.token_hex(24)
        self.tasks: queue.Queue[Task] = queue.Queue()
        self.current: Task | None = None
        self.connected: set[int] = set()
        self._numbers = itertools.count(1)
        self.last_client = time.monotonic()
        self.stopping = threading.Event()
        self.wake = None  # set by the GUI pump
        self._socket: socket.socket | None = None
        self._file = None

    # -- lifecycle -------------------------------------------------------------

    def start(self) -> dict:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        self._socket = server
        record = {
            "pid": os.getpid(),
            "port": server.getsockname()[1],
            "token": self.token,
            "gui": self.gui,
            "protocol": protocol.PROTOCOL_VERSION,
            "started": time.time(),
            **self.info,
        }
        self._file = protocol.publish(record)
        threading.Thread(target=self._accept, name="freecad-mcp-accept", daemon=True).start()
        return record

    def stop(self) -> None:
        self.stopping.set()
        if self._file is not None:
            self._file.unlink(missing_ok=True)
        if self._socket is not None:
            self._socket.close()

    @property
    def clients(self) -> int:
        return len(self.connected)

    # -- client threads --------------------------------------------------------

    def _accept(self) -> None:
        while not self.stopping.is_set():
            try:
                sock, _ = self._socket.accept()
            except OSError:
                return
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            threading.Thread(
                target=self._client, args=(sock,), name="freecad-mcp-client", daemon=True
            ).start()

    def _client(self, sock) -> None:
        number = None
        try:
            sock.settimeout(10.0)
            hello = protocol.receive(sock)
            if not secrets.compare_digest(str(hello.get("token", "")), self.token):
                protocol.send(sock, _error("BRIDGE_REFUSED", "The bridge token does not match."))
                return
            if hello.get("protocol") != protocol.PROTOCOL_VERSION:
                message = (
                    f"FreeCAD runs bridge protocol {protocol.PROTOCOL_VERSION}, not {hello.get('protocol')}."
                )
                protocol.send(
                    sock,
                    _error(
                        "BRIDGE_VERSION_MISMATCH",
                        message,
                        "Save your work and restart FreeCAD to load the update.",
                    ),
                )
                return
            number = next(self._numbers)
            settings = {**(hello.get("settings") or {}), "client": number, "clients": self.connected}
            protocol.send(sock, {"ok": True, "result": {"pid": os.getpid(), "gui": self.gui, **self.info}})
            sock.settimeout(None)
            self.connected.add(number)
            while not self.stopping.is_set():
                protocol.send(sock, self._handle(protocol.receive(sock), settings))
        except (OSError, ValueError):
            pass
        finally:
            if number in self.connected:
                self.connected.discard(number)
                self.last_client = time.monotonic()
            sock.close()

    def _handle(self, request: dict, settings: dict) -> dict:
        method = str(request.get("method"))
        params = request.get("params") or {}
        if method == "status":  # answered here, so it works while the main thread is busy
            return {"ok": True, "result": self.status()}
        if method == "settings":
            settings.update(params)
            return {"ok": True, "result": {}}
        task = Task(method, params, dict(settings))
        self.tasks.put(task)
        if self.wake is not None:
            self.wake()
        timeout = float(request.get("timeout") or 300.0)
        if task.done.wait(timeout):
            return task.response
        if task.cancel():
            busy = self.status().get("running")
            detail = f" It is busy with {busy['method']} ({busy['seconds']:.0f} s)." if busy else ""
            return _error(
                "TIMEOUT",
                f"FreeCAD did not start the request within {timeout:.0f} s.{detail}",
                "Nothing was changed. Check FreeCAD for an open dialog, then retry.",
            )
        return _error(
            "TASK_RUNNING",
            f"FreeCAD is still working on this after {timeout:.0f} s.",
            "It keeps running and may still finish. Inspect the model before repeating anything.",
        )

    def status(self) -> dict:
        task = self.current
        out: dict = {"queued": self.tasks.qsize(), "clients": self.clients}
        if task is not None and task.started is not None:
            out["running"] = {"method": task.method, "seconds": round(time.monotonic() - task.started, 1)}
        return out

    # -- main thread -----------------------------------------------------------

    def run_next(self, block: float | None = None) -> bool:
        """Run one queued task on the calling (main) thread."""
        try:
            task = self.tasks.get(timeout=block) if block else self.tasks.get_nowait()
        except queue.Empty:
            return False
        if not task.begin():
            return True
        self.current = task
        try:
            task.finish(self._dispatch(task.method, task.params, task.settings))
        except BaseException as exc:  # noqa: BLE001 - every failure is reported to the client
            task.finish(describe_exception(exc))
        finally:
            self.current = None
        return True


def _error(code: str, message: str, hint: str = "", details: dict | None = None) -> dict:
    error: dict = {"code": code, "message": message}
    if hint:
        error["hint"] = hint
    if details:
        error["details"] = details
    return {"ok": False, "error": error}


def describe_exception(exc: BaseException) -> dict:
    code = getattr(exc, "code", None)
    if isinstance(code, str):
        return _error(
            code,
            getattr(exc, "message", None) or str(exc),
            getattr(exc, "hint", ""),
            getattr(exc, "details", None),
        )
    return _error(
        "UNEXPECTED_ERROR",
        f"{type(exc).__name__}: {exc}",
        "This is an internal error in the FreeCAD MCP server.",
        {"traceback": traceback.format_exc(limit=-8)},
    )


# ---------------------------------------------------------------------------
# the two main-thread pumps
# ---------------------------------------------------------------------------


class GuiPump:
    """Runs tasks from FreeCAD's event loop, one per wake-up."""

    def __init__(self, host: Host):
        from PySide import QtCore, QtWidgets

        pump = self

        class Bell(QtCore.QObject):
            rung = QtCore.Signal()

        self._app = QtWidgets.QApplication
        self._timer = QtCore.QTimer.singleShot
        self._no_button = QtCore.Qt.NoButton
        self._host = host
        self._busy = False
        self._waiting_since: float | None = None
        self.bell = Bell()
        self.bell.rung.connect(pump.pump, QtCore.Qt.QueuedConnection)
        host.wake = self.bell.rung.emit

    def pump(self) -> None:
        if self._busy or self._host.tasks.empty():
            return
        if self._app.mouseButtons() != self._no_button:
            # Running a command while the user drags crashes the 3D view's navigation.
            self._waiting_since = self._waiting_since or time.monotonic()
            if time.monotonic() - self._waiting_since < _MOUSE_PATIENCE:
                self._timer(50, self.pump)
                return
        self._waiting_since = None
        self._busy = True
        try:
            self._host.run_next()
        finally:
            self._busy = False
        if not self._host.tasks.empty():
            self._timer(0, self.pump)


def serve_forever(host: Host, before_exit=None) -> None:
    """The headless main loop. Returns once the owner and every client are gone."""
    while not host.stopping.is_set():
        host.run_next(block=0.5)
        if host.clients or host.owner_pid is None or protocol.pid_alive(host.owner_pid):
            continue
        if time.monotonic() - host.last_client > _ORPHAN_SECONDS:
            break
    if before_exit is not None:
        before_exit()
    host.stop()
