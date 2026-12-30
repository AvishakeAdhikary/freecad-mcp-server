"""Run a compiled plan in FreeCAD, one bridge request per step.

* Each step (all the operations one plan feature compiles to) is a single request, so every
  step gets the configured call timeout. Selectors and references travel as placeholders and
  are resolved inside FreeCAD against the live model (:mod:`freecad_mcp.cad.steps`).
* A step is one undo step in FreeCAD. When any of its operations fails, everything that step
  did is rolled back; completed steps stay. The record says exactly what exists.
* After a failure the bridge tries, in a hidden copy, what else would fail and whether a
  smaller size works. This never changes the model and never hides the original error.
* A step that is still running when its time is up is marked ``unknown``. It is not sent
  again; a resume first asks FreeCAD how it ended.
* Steps already ``done`` in a resumed record are skipped, which makes a resume idempotent.
"""

from __future__ import annotations

import logging
import time

from ..dsl.ir import PlanIR
from ..dsl.steps import TARGETS, CompiledStep, NodeName, RefName, SelectorArg, StepResult
from ..util.result import ToolError
from .checkpoint import DONE, FAILED, PENDING, UNKNOWN, CheckpointStore, ExecutionRecord, NodeRecord

logger = logging.getLogger(__name__)

__all__ = ["TARGETS", "Runner", "payload"]

#: Error codes that mean "it may still finish", as opposed to "it failed".
_UNDECIDED = frozenset({"TASK_RUNNING", "FREECAD_DISCONNECTED"})
#: Seconds the failure scan may take.
SCAN_BUDGET = 20.0


# ---------------------------------------------------------------------------
# steps as requests
# ---------------------------------------------------------------------------


def _encode(value):
    """Placeholders in the form :func:`freecad_mcp.cad.steps.materialize` understands."""
    if isinstance(value, SelectorArg):
        return {"$selector": value.name, "many": value.many}
    if isinstance(value, NodeName):
        return {"$node": value.node_id}
    if isinstance(value, RefName):
        return {"$ref": value.name}
    if isinstance(value, StepResult):
        return {"$result": value.call, "key": value.key}
    if isinstance(value, (list, tuple)):
        return [_encode(v) for v in value]
    if hasattr(value, "items"):
        return {k: _encode(v) for k, v in value.items()}
    return value


def payload(ir: PlanIR, step: CompiledStep) -> dict:
    """Everything FreeCAD needs to run ``step`` except the names of earlier features."""
    node = ir.node(step.node_id)
    return {
        "id": step.node_id,
        "calls": [{"target": c.target, "kwargs": _encode(c.kwargs)} for c in step.calls],
        "selectors": {name: selector.to_dict() for name, selector in node.selectors.items()},
        "deps": list(node.deps),
        "result_call": step.result_call,
        "result_key": step.result_key,
        "rename": ir.execution.get("name_features", True) and step.kind in ("feature", "sketch"),
        "check": ir.execution.get("rebuild_each", False),
    }


def rehearse(session, ir: PlanIR, steps: list[CompiledStep], budget: float = 120.0) -> dict:
    """Build the plan in a hidden document inside FreeCAD and throw it away."""
    return session.request(
        "rehearse",
        {
            "steps": [payload(ir, step) for step in steps],
            "document": {"mode": ir.document["mode"], "type": ir.document["type"]},
            "budget": budget,
            "expect": dict(ir.verification),
        },
        timeout=budget + 30.0,
    )


# ---------------------------------------------------------------------------
# resuming
# ---------------------------------------------------------------------------


def _adopt_edited_plan(record: ExecutionRecord, ir: PlanIR) -> None:
    """Resume with a plan whose unfinished steps were edited: the usual fix.

    Completed and timed-out steps must be unchanged, and no edited or new step may come
    before a completed one, because it would run after features that follow it in the plan.
    """
    wanted = {n.id: n.node_hash for n in ir.ordered_nodes()}
    kept = [i for i in record.order if record.nodes[i].status in (DONE, UNKNOWN)]
    changed = [i for i in kept if wanted.get(i) != record.nodes[i].node_hash]
    if changed:
        raise ToolError(
            "RESUME_MISMATCH",
            f"Completed steps changed or were removed: {', '.join(changed)}.",
            hint="Only steps that have not completed can be edited before resuming. "
            "Run the new plan without resume_from instead.",
            details={"recorded": record.plan_id, "given": ir.plan_id},
        )
    order = list(wanted)
    last_kept = max((order.index(i) for i in kept), default=-1)
    edited = [
        i
        for i in order[: last_kept + 1]
        if i not in kept and (i not in record.nodes or record.nodes[i].node_hash != wanted[i])
    ]
    if edited:
        raise ToolError(
            "RESUME_MISMATCH",
            f"Edited or new steps come before completed ones: {', '.join(edited)}.",
            hint="They would run after features that follow them in the plan. Run the new "
            "plan without resume_from instead.",
        )
    record.nodes = {
        i: record.nodes[i]
        if i in record.nodes and record.nodes[i].node_hash == node_hash
        else NodeRecord(i, node_hash)
        for i, node_hash in wanted.items()
    }
    record.order = order
    record.plan_id = ir.plan_id


def _reconcile(session, record: ExecutionRecord, parameters: list[dict]) -> dict:
    """Compare the record with the model, and learn how timed-out steps ended."""
    unknown = record.ids_with(UNKNOWN)
    found = session.request(
        "reconcile",
        {
            "execution_id": record.execution_id,
            "document": {k: record.document.get(k) for k in ("name", "title", "path")},
            "done": record.features(),
            "unknown": unknown,
            "parameters": parameters,
        },
    )
    record.document.update(found["document"])
    report: dict = {}
    for node_id in unknown:
        node = record.nodes[node_id]
        if node_id in found["adopted"]:
            node.status, node.tree_name, node.error = DONE, found["adopted"][node_id], None
            report[node_id] = "it had finished after its timeout; kept"
        else:
            node.status, node.error = PENDING, None
            report[node_id] = "it had not finished; will run again"
    for node_id in record.ids_with(FAILED):
        record.nodes[node_id].status, record.nodes[node_id].error = PENDING, None
    return report


def _error_dict(exc: BaseException) -> dict:
    error = {
        "code": str(getattr(exc, "code", None) or "STEP_FAILED"),
        "message": getattr(exc, "message", None) or str(exc),
    }
    for key in ("hint", "details"):
        value = getattr(exc, key, None)
        if value:
            error[key] = value
    return error


# ---------------------------------------------------------------------------
# the runner
# ---------------------------------------------------------------------------


def _removed_by(ir: PlanIR, node) -> list[str]:
    """Plan ids whose features ``node`` takes out of the model."""
    if node.op == "edit" and node.args.get("action") == "delete":
        return [node.args["feature"]]
    if node.op == "sheet_metal" and node.args.get("type") == "fold":
        return [n.id for n in ir.nodes if n.op == "sheet_metal" and n.args.get("type") == "flat_pattern"]
    return []


class Runner:
    def __init__(self, session, store: CheckpointStore):
        self.session = session
        self.store = store

    def run(
        self,
        ir: PlanIR,
        steps: list[CompiledStep],
        *,
        verify: bool = True,
        resume_from: str | None = None,
        verbose: bool = False,
    ) -> dict:
        record, reconciled = self._start(ir, steps, resume_from)
        timings: dict[str, float] = {}
        failure: dict | None = None
        failed_id: str | None = None
        reports: dict[str, dict] = {}
        answers: dict[str, dict] = {}
        warnings = list(ir.warnings)
        for step in steps:
            node = record.nodes[step.node_id]
            if node.status == DONE:
                continue
            started = time.perf_counter()
            try:
                self._run_step(ir, record, node, step, reports if verbose else None, answers, warnings)
            except BaseException as exc:  # noqa: BLE001 - recorded and reported
                failure = self._failed(record, node, exc)
            finally:
                node.seconds = timings[step.node_id] = round(time.perf_counter() - started, 3)
                self.store.save(record)
            if node.status != DONE:
                failed_id = step.node_id
                if node.status == UNKNOWN or ir.execution.get("stop_on_error", True):
                    break

        scanned = None
        if failed_id is not None and record.nodes[failed_id].status == FAILED:
            scanned = self._scan(ir, steps, record, failed_id)
        verification = None
        if failed_id is None:
            self.session.request("finish_plan", {"document": record.document["name"]})
            if verify:
                verification = self._verify(ir, record)
        out = self._result(ir, record, failed_id, failure, verification, reconciled, scanned)
        if answers:  # what an analysis or a CAM job found
            out["results"] = answers
        if warnings:
            out["warnings"] = warnings
        if verbose:
            out["document"] = {k: v for k, v in record.document.items() if k != "parameters"}
            out["steps"] = {
                i: {"status": n.status, "tree_name": n.tree_name, "seconds": n.seconds, **reports.get(i, {})}
                for i, n in record.nodes.items()
            }
            out["timings_s"] = timings
        return out

    # -- start -----------------------------------------------------------------

    def _start(self, ir: PlanIR, steps, resume_from: str | None) -> tuple[ExecutionRecord, dict | None]:
        if resume_from:
            record = self.store.load(resume_from)
            if record is None:
                raise ToolError(
                    "RESUME_MISMATCH",
                    f"No execution '{resume_from}' is known.",
                    hint="Use the execution_id a previous execute_cad_plan returned.",
                )
            if record.plan_id != ir.plan_id:
                _adopt_edited_plan(record, ir)
            reconciled = _reconcile(self.session, record, ir.live_parameters())
            record.status = "running"
            self.store.save(record)
            return record, reconciled

        record = ExecutionRecord.new(ir.plan_id, [(n.id, n.node_hash) for n in ir.ordered_nodes()])
        spec = ir.document
        opened = self.session.request(
            "open_plan",
            {
                "document": {"mode": spec["mode"], "type": spec["type"], "template": spec.get("template")},
                "node_ids": [n.id for n in ir.nodes],
                "name_features": ir.execution.get("name_features", True),
                "parameters": ir.live_parameters(),
            },
        )
        record.document = opened
        self.store.save(record)
        return record, None

    # -- one step --------------------------------------------------------------

    def _run_step(
        self, ir, record: ExecutionRecord, node: NodeRecord, step: CompiledStep, reports, answers, warnings
    ) -> None:
        request = {
            **payload(ir, step),
            "execution_id": record.execution_id,
            "document": record.document["name"],
            "names": record.features(),
            "report": reports is not None,
        }
        links = ir.node(step.node_id).links
        if links and record.document.get("parameters"):
            request["links"] = {"names": record.document["parameters"], "fields": dict(links)}
        result = self.session.request("step", request)
        node.tree_name = result.get("tree_name")
        node.status, node.error = DONE, None
        for gone in _removed_by(ir, ir.node(step.node_id)):
            if gone in record.nodes:
                record.nodes[gone].tree_name = None  # nothing to look for any more
        if reports is not None:
            reports[step.node_id] = {k: result[k] for k in ("linked", "result") if result.get(k)}
        elif result.get("result"):
            answers[step.node_id] = result["result"]
        if step.node_id not in answers:  # an answer carries its own warnings
            warnings += [f"{step.node_id}: {w}" for w in result.get("warnings") or ()]

    @staticmethod
    def _failed(record: ExecutionRecord, node: NodeRecord, exc: BaseException) -> dict:
        if getattr(exc, "code", "") in _UNDECIDED:
            node.status = UNKNOWN
            return {
                "code": "STEP_OUTCOME_UNKNOWN",
                "message": f"'{node.id}' did not report back: {getattr(exc, 'message', exc)}",
                "hint": f"execute_cad_plan(plan, resume_from='{record.execution_id}') first asks FreeCAD "
                "how the step ended, then continues.",
            }
        node.status = FAILED
        node.error = _error_dict(exc)
        return node.error

    # -- after the steps -------------------------------------------------------

    def _scan(self, ir: PlanIR, steps, record: ExecutionRecord, failed_id: str) -> dict | None:
        """What else would fail, and a size that works. Best effort: silence is not an error."""
        if ir.document["type"] == "drawing":
            return None
        by_id = {step.node_id: step for step in steps}
        left = [i for i in record.order if record.nodes[i].status == PENDING and i != failed_id]
        try:
            return self.session.request(
                "scan",
                {
                    "document": record.document["name"],
                    "failed": payload(ir, by_id[failed_id]),
                    "remaining": [payload(ir, by_id[i]) for i in left],
                    "names": record.features(),
                    "budget": SCAN_BUDGET,
                },
                timeout=SCAN_BUDGET + 30.0,
            )
        except Exception as exc:  # noqa: BLE001 - the original error matters, not this one
            logger.info("failure scan skipped: %s", exc)
            return None

    def _verify(self, ir: PlanIR, record: ExecutionRecord) -> dict:
        return self.session.request(
            "verify",
            {
                "document": record.document["name"],
                "names": record.features(),
                "expect": dict(ir.verification),
            },
        )

    def _result(self, ir, record, failed_id, failure, verification, reconciled, scanned) -> dict:
        completed = record.ids_with(DONE)
        if failed_id is None:
            status = "done" if verification is None or verification["ok"] else "verify_failed"
        else:
            status = "partial" if completed else "failed"
        record.status = status
        self.store.save(record)

        result: dict = {
            "ok": status == "done",
            "status": status,
            "execution_id": record.execution_id,
            "plan_id": record.plan_id,
            "completed": completed,
        }
        if failed_id:
            result["failed"] = failed_id
            result["error"] = dict(failure or {})
            if scanned and scanned.get("suggestion"):
                result["error"]["suggestion"] = scanned["suggestion"]
            if scanned and scanned.get("also_failing"):
                result["also_failing"] = scanned["also_failing"]
            pending = [i for i in record.order if record.nodes[i].status == PENDING and i != failed_id]
            if pending:
                result["not_run"] = pending
            result["resume"] = f"execute_cad_plan(plan, resume_from='{record.execution_id}')"
        if verification is not None:
            result["verify"] = verification
            if not verification["ok"]:
                result["error"] = {
                    "code": "VERIFICATION_FAILED",
                    "message": "The plan ran, but the model failed verification.",
                    "hint": "See verify.failed; analyze_model(features) shows rebuild errors.",
                }
        renamed = {i: name for i, name in record.features().items() if name != i}
        if renamed:  # tree names that differ from the plan's ids
            result["features"] = renamed
        if reconciled:
            result["reconciled"] = reconciled
        if self.store.persist_error:
            result["checkpoint_warning"] = f"checkpoint not written to disk: {self.store.persist_error}"
        return result
