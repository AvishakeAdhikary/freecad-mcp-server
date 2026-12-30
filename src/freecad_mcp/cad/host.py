"""Start the bridge inside FreeCAD and dispatch its requests.

``start()`` is called by the FreeCAD add-on and by ``bridge/startup.py``.
"""

from __future__ import annotations

import os
import sys

from .. import __version__
from ..bridge import host as bridge
from ..util.result import ToolError
from . import steps, table, window
from .session import CadSession, app

SESSION = CadSession()
_running: bridge.Host | None = None
_pump = None


def running() -> bridge.Host | None:
    return _running


def info() -> dict:
    version = app().Version()
    return {
        "server_version": __version__,
        "freecad_version": ".".join(version[:3]),
        "freecad_revision": version[3] if len(version) > 3 else "",
        "python": ".".join(str(n) for n in sys.version_info[:3]),
        "executable": sys.executable,
        "profile": app().getUserAppDataDir(),
    }


def start(owner_pid: int | None = None):
    """Start serving. Returns at once with a window; headless, runs until no longer needed."""
    global _running, _pump
    if _running is not None:
        return _running
    gui = bool(app().GuiUp)
    _running = bridge.Host(dispatch, gui=gui, info=info(), owner_pid=owner_pid)
    if gui:
        _pump = bridge.GuiPump(_running)
        _running.start()
        app().addDocumentObserver(_watcher)
        app().Console.PrintMessage("FreeCAD MCP bridge is running.\n")
        return _running
    _running.start()
    bridge.serve_forever(_running, before_exit=_rescue)
    os._exit(0)


_watcher = window.Watcher()


def stop() -> None:
    global _running, _pump
    if _running is not None:
        _running.stop()
        if app().GuiUp:
            app().removeDocumentObserver(_watcher)
        _running = _pump = None


def _rescue() -> None:
    """Headless exit: keep a copy of every unsaved document. Nothing is discarded silently."""
    from ..bridge.protocol import state_root
    from .ops import documents

    folder = state_root() / "recovery"
    for doc in documents.user_documents():
        if doc.Objects and documents.is_dirty(doc):
            folder.mkdir(parents=True, exist_ok=True)
            doc.saveCopy(str(folder / f"{doc.Label}-{os.getpid()}.FCStd"))


# ---------------------------------------------------------------------------
# dispatch (main thread)
# ---------------------------------------------------------------------------


class _Current:
    """The document each client works in.

    FreeCAD has one active document for everybody. When another client moved it since a client's
    last request, that client gets its own back; when the user switched tabs, the user wins.
    A client whose document is gone does not fall through to somebody else's.
    """

    def __init__(self):
        self.mine: dict[int, str] = {}
        self.left: str | None = None  # what the last request left active
        self.by: int | None = None
        self.open: set[str] = set()
        self.closing = False  # the last request closed one: the window switches tabs a moment later

    def enter(self, client: int | None, connected=()) -> None:
        self.mine = {k: v for k, v in self.mine.items() if k == client or k in connected}
        SESSION.foreign = SESSION.chosen = None
        now, self.open = app().ActiveDocument, set(app().listDocuments())
        if client not in self.mine:
            return
        wanted = app().listDocuments().get(self.mine[client])
        if wanted is None:
            # FreeCAD brought some other document to the front when this client's was closed.
            if now is not None and self._others(client, now.Name):
                SESSION.foreign = now.Name
        elif self.by != client and (self.closing or (now.Name if now else None) == self.left):
            SESSION.activate(wanted)
            SESSION.chosen = None

    def leave(self, client: int | None) -> None:
        now = app().ActiveDocument
        still_open = set(app().listDocuments())
        self.closing = bool(self.open - still_open)
        self.left, self.by = (now.Name if now else None), client
        if client is None or now is None or now.Name == SESSION.foreign:
            return
        closed = client in self.mine and self.mine[client] not in still_open
        if now.Name == SESSION.chosen or not (closed and self._others(client, now.Name)):
            self.mine[client] = now.Name

    def _others(self, client: int, name: str) -> bool:
        return any(theirs == name for number, theirs in self.mine.items() if number != client)


_current = _Current()


def dispatch(method: str, params: dict, settings: dict) -> dict:
    client = settings.get("client")
    _current.enter(client, settings.get("clients", ()))
    try:
        return _dispatch(method, params, settings)
    finally:
        _current.leave(client)


def _dispatch(method: str, params: dict, settings: dict) -> dict:
    SESSION.configure(settings)
    handler = _METHODS.get(method)
    if handler is None:
        raise ToolError("BRIDGE_REFUSED", f"Unknown request '{method}'.")
    with window.still():
        result = handler(params)
        if method == "finish_plan" and app().ActiveDocument is not None:
            window.fit(app().ActiveDocument)
    from .ops.documents import doc_state

    return {"ok": True, "result": result, "state": doc_state(SESSION)}


def _call(params: dict) -> dict:
    target = params["target"]
    try:
        function = table.lookup(target)
    except KeyError:
        raise ToolError("BRIDGE_REFUSED", f"'{target}' is not an operation of this server.") from None
    context = {"id": target, "names": {}, "selectors": {}}
    args = steps.materialize(SESSION, params.get("args") or [], context, [])
    kwargs = steps.materialize(SESSION, params.get("kwargs") or {}, context, [])

    def work():
        return function(SESSION, *args, **kwargs)

    if target in table.READ_ONLY:
        return work()
    doc = app().ActiveDocument
    size = window.extent(doc)
    out = steps.transaction(SESSION, target.partition(".")[2], work)
    if doc is not None and app().ActiveDocument is doc:
        window.follow(doc, size)
    return out


_METHODS = {
    "call": _call,
    "info": lambda p: info(),
    "open_plan": lambda p: steps.open_plan_document(SESSION, **p),
    "step": lambda p: steps.run_step(SESSION, p),
    "reconcile": lambda p: steps.reconcile(SESSION, **p),
    "verify": lambda p: steps.verify(SESSION, **p),
    "finish_plan": lambda p: steps.finish_plan(SESSION, **p),
    "rehearse": lambda p: steps.rehearse(SESSION, **p),
    "scan": lambda p: steps.scan(SESSION, **p),
}
