"""A stand-in for :class:`freecad_mcp.bridge.client.FreeCADSession` that records every request."""

from __future__ import annotations

from freecad_mcp.util.result import ToolError


class FakeFreeCAD:
    """Answers the runner's requests the way the bridge does, without any geometry.

    ``fail`` maps a step id to the error it raises; ``built`` holds the features that exist.
    """

    def __init__(self, fail: dict[str, ToolError] | None = None):
        self.fail = dict(fail or {})
        self.built: dict[str, str] = {}
        self.sent: list[tuple[str, dict]] = []
        self.app = {"pid": 0}
        self.scan_answer: dict | None = {}
        self.verify_ok = True
        self.finished_late: set[str] = set()

    def methods(self) -> list[str]:
        return [method for method, _ in self.sent]

    def steps(self) -> list[str]:
        return [params["id"] for method, params in self.sent if method == "step"]

    def request(self, method, params=None, timeout=None):
        params = params or {}
        self.sent.append((method, params))
        return getattr(self, f"_{method}")(params)

    def _open_plan(self, params):
        return {"name": "Plan", "title": "Plan", "path": None, "type": params["document"]["type"]}

    def _step(self, params):
        error = self.fail.get(params["id"])
        if error is not None:
            raise error
        self.built[params["id"]] = params["id"]
        return {"tree_name": params["id"]}

    def _scan(self, params):
        if self.scan_answer is None:
            raise ToolError("TIMEOUT", "the scan took too long")
        return self.scan_answer

    def _finish_plan(self, params):
        return {}

    def _verify(self, params):
        return {"ok": self.verify_ok, "body": {"bodies": 1}}

    def _reconcile(self, params):
        missing = [i for i in params["done"] if i not in self.built]
        if missing:
            raise ToolError("RESUME_MISMATCH", "Completed work is gone.", details={"missing": missing})
        adopted = {i: i for i in params["unknown"] if i in self.finished_late}
        self.built.update(adopted)
        return {"document": params["document"], "adopted": adopted}
