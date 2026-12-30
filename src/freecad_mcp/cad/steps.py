"""Plan steps inside FreeCAD: run one, rehearse many, scan after a failure.

A step is the ordered calls one plan feature compiles to. Its placeholders (selectors,
names of earlier features, results of earlier calls) are resolved here, against the live
model, so a whole step costs one request. Each step is one undo transaction: if any call
fails, everything the step did is rolled back.
"""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

from ..util.plan_errors import DslError
from ..util.result import ToolError
from . import selection, table
from .offscreen import snapshot
from .ops import documents
from .references import rebuild
from .session import app, errors_in, find_object

#: Outcomes of recent steps, so a client that timed out can learn what happened.
_OUTCOMES: dict[tuple[str, str], dict] = {}
_KEEP = 500

#: Calls with effects outside the document: a rehearsal validates but never runs them.
SIDE_EFFECTS = frozenset(
    {
        "documents.save_document",
        "documents.export_document",
        "assemblies.save_body_as_part",
        "rendering.render",
        "scripting.run_macro",
        "addins.add_addin",
        "fasteners.prepare_fastener",
        "cam.cam_job",
        "fem.fem_analysis",
    }
)

#: Calls made for their answer: a plan always brings it back.
REPORTED = frozenset({"cam.cam_job", "fem.fem_analysis"})


# ---------------------------------------------------------------------------
# transactions
# ---------------------------------------------------------------------------


def transaction(session, label: str, work):
    """Run ``work()`` as one undo step of the active document; roll back if it raises."""
    doc = app().ActiveDocument
    if doc is None:
        return work()
    if doc.UndoMode == 0:
        doc.UndoMode = 1
    sketch, body = session._sketches.get(doc.Name), session._bodies.get(doc.Name)
    name = doc.Name
    doc.openTransaction(label)
    try:
        result = work()
    except BaseException:
        if name in app().listDocuments():
            doc.abortTransaction()
            rebuild(doc)
            _restore(session._sketches, name, sketch)
            _restore(session._bodies, name, body)
        raise
    if name in app().listDocuments():
        doc.commitTransaction()
        documents.touch(doc)
    return result


def _restore(store: dict, key: str, value) -> None:
    if value is None:
        store.pop(key, None)
    else:
        store[key] = value


# ---------------------------------------------------------------------------
# placeholders
# ---------------------------------------------------------------------------


def materialize(session, value, step: dict, results: list):
    """Replace every placeholder in ``value``, at any depth."""
    if isinstance(value, list):
        return [materialize(session, v, step, results) for v in value]
    if not isinstance(value, dict):
        return value
    if "$converter" in value:
        from ..util.units import UnitConverter

        return UnitConverter(value["$converter"])
    if "$selector" in value:
        return _selected(session, value, step)
    if "$node" in value:
        name = step["names"].get(value["$node"])
        if not name:
            raise ToolError("STEP_FAILED", f"'{value['$node']}' has no tree name yet.")
        return name
    if "$ref" in value:
        return step["names"].get(value["$ref"]) or value["$ref"]
    if "$result" in value:
        earlier = results[value["$result"]] if value["$result"] < len(results) else None
        found = (earlier or {}).get(value["key"])
        if found is None or found == "":
            raise ToolError("STEP_FAILED", f"'{step['id']}': an earlier call returned no '{value['key']}'.")
        return found
    return {k: materialize(session, v, step, results) for k, v in value.items()}


def _selected(session, value: dict, step: dict):
    from .ops.analysis import selector_from
    from .resolve import resolve

    name = value["$selector"]
    selector = selector_from(step["selectors"][name])
    label = f"{step['id']}.{name}"
    indices = resolve(session, selector, step["names"], label=label)
    if value.get("many"):
        return indices
    if len(indices) == 1:
        return indices[0]
    raise DslError(
        selector.ambiguity_code,
        f"{label} needs exactly one {selector.noun} but matched {len(indices)}.",
        hint="Use count: one with near/type to narrow it, or index:.",
    )


# ---------------------------------------------------------------------------
# running a step
# ---------------------------------------------------------------------------


def run_step(session, step: dict) -> dict:
    """Run one step on the plan's document. Remembers the outcome for :func:`outcome`."""
    key = (step.get("execution_id", ""), step["id"])
    try:
        result = _run(session, step)
    except BaseException as exc:
        _remember(key, {"error": {"code": getattr(exc, "code", None) or "STEP_FAILED", "message": str(exc)}})
        raise
    _remember(key, {"result": result})
    return result


def _remember(key: tuple[str, str], value: dict) -> None:
    _OUTCOMES[key] = value
    while len(_OUTCOMES) > _KEEP:
        _OUTCOMES.pop(next(iter(_OUTCOMES)))


def _run(session, step: dict, *, skip_side_effects: bool = False) -> dict:
    _activate(session, step.get("document"))

    def work() -> dict:
        results: list = []
        for call in step["calls"]:
            if skip_side_effects and call["target"] in SIDE_EFFECTS:
                return {"tree_name": None, "skipped": True}
            kwargs = {k: materialize(session, v, step, results) for k, v in call["kwargs"].items()}
            kwargs = _with_converter(call["target"], kwargs)
            results.append(table.lookup(call["target"])(session, **kwargs))
        return _finish(session, step, results)

    if all(call["target"] in table.READ_ONLY for call in step["calls"]):
        return work()  # saving or exporting changes nothing, so the document stays "saved"
    return transaction(session, step["id"], work)


def _with_converter(target: str, kwargs: dict) -> dict:
    """Plan steps are always in millimetres; operations that take a converter get one."""
    import inspect

    if "converter" not in kwargs and "converter" in inspect.signature(table.lookup(target)).parameters:
        from ..util.units import UnitConverter

        kwargs["converter"] = UnitConverter("mm")
    return kwargs


def _finish(session, step: dict, results: list) -> dict:
    result = results[step["result_call"]] or {}
    out: dict = {"tree_name": None}
    if step.get("result_key"):
        name = result.get(step["result_key"])
        if not name:
            raise ToolError("STEP_FAILED", f"'{step['id']}' finished but reported no feature name.")
        out["tree_name"] = _rename(session, name, step) if step.get("rename") else name
    doc = app().ActiveDocument
    if step.get("links") and doc is not None:
        from .ops.parameters import link_step

        ids = next(
            (r["geometry_ids"] for r in results if isinstance(r, dict) and r.get("geometry_ids")), None
        )
        linked = link_step(session, doc, out["tree_name"], step["links"], ids)
        if linked:
            out["linked"] = linked
    if step.get("check") and doc is not None:
        problems = errors_in(doc)
        if problems:
            raise ToolError(
                "STEP_REBUILD_ERRORS",
                f"The model has {len(problems)} error(s) after '{step['id']}'.",
                hint="analyze_model(features) shows which feature is failing.",
                details={"errors": problems},
            )
    warnings = [w for r in results if isinstance(r, dict) for w in r.get("warnings") or ()]
    if warnings:
        out["warnings"] = warnings
    if step.get("report") or any(call["target"] in REPORTED for call in step["calls"]):
        out["result"] = result
    return out


def _rename(session, current: str, step: dict) -> str:
    doc = session.active_doc()
    wanted = step["id"]
    if current == wanted:
        return current
    taken = find_object(doc, wanted)
    made = find_object(doc, current)
    if taken is not None and taken is not made:
        raise ToolError(
            "FEATURE_NAME_COLLISION",
            f"Cannot name the new feature '{wanted}': an object with that name exists.",
            hint="Use a different plan id or set execution.name_features: false.",
        )
    if made is None:
        return current
    made.Label = wanted
    return made.Label


def _activate(session, name) -> None:
    if not name:
        return
    doc = app().listDocuments().get(name)
    if doc is None:
        raise ToolError(
            "DOCUMENT_NOT_FOUND",
            "The document this plan was building is no longer open.",
            hint="Reopen it, or run the plan again without resume_from.",
        )
    session.activate(doc)


# ---------------------------------------------------------------------------
# start, reconcile, verify
# ---------------------------------------------------------------------------


def open_plan_document(
    session, document: dict, node_ids: list[str], name_features: bool = True, parameters: list | None = None
) -> dict:
    if document["mode"] == "new":
        documents.new_document(session, document["type"], document.get("template"))
        doc = session.active_doc()
    else:
        doc = session.require_doc(document["type"].upper())
    if name_features:
        taken = sorted({o.Label for o in doc.Objects} & set(node_ids))
        if taken:
            raise ToolError(
                "FEATURE_NAME_COLLISION",
                f"The document already has features named {', '.join(taken)}.",
                hint="Rename those plan ids, use document.mode: new, or set execution.name_features: false.",
            )
    out = {"name": doc.Name, "title": doc.Label, "path": documents.path_of(doc) or None}
    out["parameters"] = _define(session, doc, parameters)
    return out


def reconcile(
    session, execution_id: str, document: dict, done: dict, unknown: list[str], parameters: list | None = None
) -> dict:
    """Before a resume: are the finished features still there, and how did timed-out steps end?"""
    doc = app().listDocuments().get(document.get("name") or "")
    if doc is None and document.get("path"):
        doc = documents.find_document(document["path"])
        if doc is None and os.path.isfile(document["path"]):
            documents.open_document(session, document["path"])
            doc = app().ActiveDocument
    if doc is None:
        raise ToolError(
            "RESUME_MISMATCH",
            f"The document '{document.get('title')}' this execution built is not open.",
            hint="It was closed before it was saved. Run the plan again without resume_from.",
        )
    session.activate(doc)
    missing = [node for node, name in done.items() if name and find_object(doc, name) is None]
    if missing:
        raise ToolError(
            "RESUME_MISMATCH",
            f"Features completed earlier are no longer in the model: {', '.join(missing)}.",
            hint="The model changed since the run. Start a fresh execution instead of resuming.",
            details={"missing": missing},
        )
    adopted = {}
    for node in unknown:
        known = _OUTCOMES.get((execution_id, node))
        if known and "result" in known:
            adopted[node] = known["result"].get("tree_name")
    where = {"name": doc.Name, "title": doc.Label, "path": documents.path_of(doc) or None}
    where["parameters"] = _define(session, doc, parameters)
    return {"document": where, "adopted": adopted}


def _define(session, doc, wanted: list | None) -> dict:
    from .ops.parameters import define

    return transaction(session, "Parameters", lambda: define(doc, wanted)) if wanted else {}


def verify(session, document: str, names: dict, expect: dict) -> dict:
    _activate(session, document)
    doc = session.active_doc()
    if expect.get("rebuild", True):
        rebuild(doc)
    failed: list[dict] = []
    problems = errors_in(doc)
    allowed = expect.get("max_errors", 0)
    if len(problems) > allowed:
        failed.append(
            {
                "check": "rebuild_errors",
                "expected": f"<= {allowed}",
                "actual": len(problems),
                "errors": problems[:10],
            }
        )
    missing = [node for node, name in names.items() if name and find_object(doc, name) is None]
    if missing:
        failed.append({"check": "features_present", "missing": missing})
    result: dict = {"ok": True, "errors": len(problems)}
    if session.doc_type(doc) == "PART":
        body = result["body"] = selection.body_summary(doc)
        failed += _check_body(body, expect)
    if failed:
        result.update(ok=False, failed=failed)
    return result


def _check_body(body: dict, expect: dict) -> list[dict]:
    failed = []
    if "bodies" in expect and body["bodies"] != expect["bodies"]:
        failed.append({"check": "bodies", "expected": expect["bodies"], "actual": body["bodies"]})
    if "volume_mm3" in expect:
        wanted, tolerance, actual = expect["volume_mm3"], expect["volume_tolerance"], body["volume_mm3"]
        if wanted == 0 or abs(actual - wanted) / abs(wanted) > tolerance:
            failed.append(
                {"check": "volume", "expected_mm3": wanted, "actual_mm3": actual, "tolerance": tolerance}
            )
    return failed


def finish_plan(session, document: str) -> dict:
    """Close a sketch the plan left open."""
    from .ops.sketches import exit_sketch

    _activate(session, document)
    return exit_sketch(session)


# ---------------------------------------------------------------------------
# rehearsal and failure scan
# ---------------------------------------------------------------------------


class _Scratch:
    """A hidden, temporary document (a copy of ``source``, or empty); the user's stays active."""

    def __init__(self, session, source=None, kind: str = "part"):
        self.session, self.source, self.kind = session, source, kind
        self.folder = None

    def __enter__(self):
        fc = app()
        self.previous, self.open = fc.ActiveDocument, set(fc.listDocuments())
        self.sketches, self.bodies = dict(self.session._sketches), dict(self.session._bodies)
        if self.source is None:
            self.doc = fc.newDocument("Rehearsal", hidden=True, temp=True)
            fc.setActiveDocument(self.doc.Name)
            documents.prepare(self.doc, self.kind.upper())
            if self.kind == "assembly":
                from .ops.assemblies import ensure_assembly

                ensure_assembly(self.doc)
        else:
            self.folder = tempfile.TemporaryDirectory(prefix="freecad-mcp-", ignore_cleanup_errors=True)
            # Not ``temporary``: FreeCAD leaves the links between files empty in such a document.
            self.doc = documents.open_native(snapshot(self.source, Path(self.folder.name)), hidden=True)
            fc.setActiveDocument(self.doc.Name)
            self.doc.UndoMode = 1
            for store in (self.session._sketches, self.session._bodies):
                if self.source.Name in store:
                    store[self.doc.Name] = store[self.source.Name]
        return self.doc

    def __exit__(self, *_):
        fc = app()
        documents.close(self.session, self.doc)
        for name in set(fc.listDocuments()) - self.open:  # copies of linked parts
            fc.closeDocument(name)
        self.session._sketches, self.session._bodies = self.sketches, self.bodies
        if self.previous is not None and self.previous.Name in fc.listDocuments():
            fc.setActiveDocument(self.previous.Name)
        if self.folder is not None:
            self.folder.cleanup()


def rehearse(
    session, steps: list[dict], document: dict, budget: float = 120.0, expect: dict | None = None
) -> dict:
    """Build the steps in a hidden document and report every step that fails."""
    source = None
    if document.get("mode") != "new":
        source = session.require_doc(document["type"].upper())
    with _Scratch(session, source, document["type"]) as doc:
        outcome = _try_steps(session, doc, steps, {}, set(), time.monotonic() + budget)
        out = {"ok": not outcome["failures"], **outcome}
        if document["type"] == "part":
            out["body"] = selection.body_summary(doc)
            wrong = _check_body(out["body"], expect or {}) if out["ok"] else []
            if wrong:
                out.update(ok=False, verification_failed=wrong)
        return out


def _try_steps(session, doc, steps: list[dict], names: dict, broken: set, deadline: float) -> dict:
    """Run steps in order on ``doc``, skipping those that depend on a failed one."""
    from .bridge_errors import error_dict

    failures, blocked, skipped, built = [], [], [], []
    names = dict(names)
    for step in steps:
        if broken & set(step["deps"]):
            broken.add(step["id"])
            blocked.append(step["id"])
            continue
        if time.monotonic() > deadline:
            skipped.append(step["id"])
            broken.add(step["id"])
            continue
        trial = {**step, "names": names, "document": doc.Name}
        try:
            result = _run(session, trial, skip_side_effects=True)
        except BaseException as exc:  # noqa: BLE001 - reported per step
            error = error_dict(exc)
            suggestion = suggest(session, trial, exc, deadline)
            if suggestion:
                error["suggestion"] = suggestion
            failures.append({"id": step["id"], "error": error})
            broken.add(step["id"])
            continue
        names[step["id"]] = result["tree_name"]
        built.append(step["id"])
    out: dict = {"built": built, "failures": failures}
    if blocked:
        out["not_checked"] = blocked
    if skipped:
        out["out_of_time"] = skipped
    return out


def scan(
    session, document: str, failed: dict, remaining: list[dict], names: dict, budget: float = 20.0
) -> dict:
    """After ``failed`` stopped a run: a tested fix for it, and what else would fail.

    Everything happens in a hidden copy, so the user's document is never touched.
    """
    source = app().listDocuments().get(document)
    if source is None:
        return {}
    deadline = time.monotonic() + budget
    with _Scratch(session, source) as doc:
        out: dict = {}
        trial = {**failed, "names": dict(names), "document": doc.Name}
        try:
            _run(session, trial, skip_side_effects=True)
        except BaseException as exc:  # noqa: BLE001 - the failure we expect
            suggestion = suggest(session, trial, exc, deadline)
            if suggestion:
                out["suggestion"] = suggestion
        also = _try_steps(session, doc, remaining, names, {failed["id"]}, deadline)
        if also["failures"]:
            out["also_failing"] = also["failures"]
        for key in ("built", "out_of_time"):
            if also.get(key):
                out["would_build" if key == "built" else key] = also[key]
        return out


# -- suggestions: only values that were actually tried --------------------------

#: call target -> the size argument worth searching, and what to call it in the plan.
_SEARCHABLE = {
    "features.add_edge_feature": ("size", {"fillet": "radius", "chamfer": "distance"}),
    "features.create_shell": ("thickness", {}),
}


def suggest(session, step: dict, error: BaseException, deadline: float) -> dict | None:
    """The largest size that works, for a fillet, chamfer or shell that is too big."""
    if getattr(error, "code", "") not in ("FEATURE_FAILED", "NULL_FEATURE"):
        return None
    position = next((i for i, c in enumerate(step["calls"]) if c["target"] in _SEARCHABLE), None)
    if position is None:
        return None
    call = step["calls"][position]
    argument, words = _SEARCHABLE[call["target"]]
    asked = call["kwargs"].get(argument)
    if not isinstance(asked, (int, float)) or asked <= 0:
        return None

    def works(value: float) -> bool:
        calls = list(step["calls"])
        calls[position] = {**call, "kwargs": {**call["kwargs"], argument: value}}
        try:
            _run(session, {**step, "calls": calls})
        except BaseException:  # noqa: BLE001 - a failed trial is an answer
            return False
        session.active_doc().undo()
        session.active_doc().recompute()
        return True

    low, high = 0.0, float(asked)
    for _ in range(12):
        if time.monotonic() > deadline or (low and (high - low) / asked < 0.02):
            break
        middle = (low + high) / 2
        if works(middle):
            low = middle
        else:
            high = middle
    if not low:
        return None
    word = words.get(call["kwargs"].get("feature_type"), argument)
    safe = _round_down(low)
    return {"field": word, "largest_working_mm": safe, "asked_mm": asked, "tested": True}


def _round_down(value: float) -> float:
    import math

    digits = 2 - math.floor(math.log10(value))
    return math.floor(value * 10**digits + 1e-9) / 10**digits
