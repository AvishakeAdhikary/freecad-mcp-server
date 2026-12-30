"""CAD plans (the YAML language) and call batches: the tools that save round trips."""

from __future__ import annotations

from typing import Any

from .. import dsl
from ..dsl import project as dsl_project
from ..execution.project import is_project_execution
from ..execution.runner import rehearse
from ..runtime import GUARD, PROJECTS, RUN_LOCK, RUNNER, SESSION, TOOLS, memory_check, tool
from ..util import result as R


@tool(connect=False, read_only=True)
def inspect_cad_plan(plan: Any, verbose: bool = False, geometry: bool = False):
    """Check a CAD plan without changing anything. ``execute_cad_plan`` runs the same checks first,
    so this is only worth a call for a large or risky plan.

    Reports every problem at once with its place (``features[2].depth``), the build order and,
    for a project, all file paths.

    Args:
        plan: As for ``execute_cad_plan``.
        verbose: Also the normalized features and the operations they compile to.
        geometry: Also build it in a hidden FreeCAD document that is thrown away: reports volume and
            bodies, and every step that fails. Fastener files are not rehearsed.
    """
    raw, base_dir = dsl_project.load_source(plan)
    if dsl_project.is_project(raw):
        report = dsl_project.inspect_project(raw, base_dir, verbose)
        if report["valid"] and geometry:
            report["geometry"] = _rehearse_project(raw, base_dir)
        size = f"{len(report.get('documents', []))} documents"
    else:
        report = dsl.inspect(raw, verbose)
        if report["valid"] and geometry:
            report["geometry"] = _rehearse(*dsl.prepare(raw))
        size = f"{len(report.get('order', []))} features"
    if not report["valid"]:
        return f"The plan has {len(report['problems'])} problem(s).", report
    built = report.get("geometry")
    if built is not None and not all(
        b.get("ok", True) for b in (built.values() if "ok" not in built else [built])
    ):
        return f"The plan is well formed ({size}), but does not build: see geometry.", report
    return f"The plan is valid: {size}.", report


def _rehearse(ir, steps) -> dict:
    SESSION.ensure()
    with RUN_LOCK:
        return rehearse(SESSION, ir, steps)


def _rehearse_project(raw: dict, base_dir) -> dict:
    """Rehearse the parts. Assemblies and drawings need their files, which do not exist yet."""
    pir = dsl_project.prepare_project(raw, base_dir)
    return {
        d.id: _rehearse(d.ir, d.steps)
        if d.ir.document["type"] == "part"
        else {"skipped": "needs the files of the documents before it"}
        for d in pir.ordered()
    }


@tool(connect=False)
def execute_cad_plan(
    plan: Any,
    dry_run: bool = False,
    verify: bool = True,
    resume_from: str | None = None,
    verbose: bool = False,
):
    """Build parts, assemblies and drawings from one YAML plan, in one call. The default for
    anything with more than one step.

    Fields of each op: ``describe_cad_ops``. Example::

        units: mm
        parameters: {width: 80}
        features:
          - {id: outline, op: sketch, plane: top,
             entities: [{type: rectangle, x1: 0, y1: 0, x2: $width, y2: 60}]}
          - {id: Base, op: extrude, profile: outline, depth: 10}
          - {id: Rounds, op: fillet, radius: 5, edges: {of: Base, direction: z, count: all}}

    A top-level ``documents:`` list makes it a project of several files that refer to each other
    as ``@id``. When a step fails, everything before it is kept, and the answer holds the error,
    tested suggestions, and other problems further on. Correct the plan and call again with
    ``resume_from``.

    Args:
        plan: YAML or JSON text, an object, or the path of a plan file.
        dry_run: Only check and compile.
        verify: Rebuild at the end and check features, errors and ``verification.expect``.
        resume_from: ``execution_id`` of the partial run to continue.
        verbose: Also per-step details and timings.
    """
    raw, base_dir = dsl_project.load_source(plan)
    if dsl_project.is_project(raw) or is_project_execution(resume_from):
        return _execute_project(raw, base_dir, dry_run, verify, resume_from, verbose)
    ir, steps = dsl.prepare(raw)
    if dry_run:
        out: dict = {
            "status": "dry_run",
            "plan_id": ir.plan_id,
            "order": list(ir.order),
            "calls": sum(len(step.calls) for step in steps),
        }
        if ir.warnings:
            out["warnings"] = list(ir.warnings)
        if verbose:
            out["compiled"] = [step.describe() for step in steps]
        return _answer({"ok": True, **out})
    SESSION.ensure()
    memory = memory_check("execute_cad_plan")
    with RUN_LOCK:
        result = RUNNER.run(ir, steps, verify=verify, resume_from=resume_from, verbose=verbose)
    if memory:
        result["memory"] = memory
    return _answer(result)


def _execute_project(raw, base_dir, dry_run: bool, verify: bool, resume_from, verbose: bool) -> dict:
    if not dsl_project.is_project(raw):
        raise R.ToolError(
            "RESUME_MISMATCH",
            f"'{resume_from}' is a project execution, but the plan is not a project.",
            hint="Resume a project with the same project plan.",
        )
    pir = dsl_project.prepare_project(raw, base_dir)
    if dry_run:
        result: dict = {
            "ok": True,
            "status": "dry_run",
            "kind": "project",
            "project_id": pir.project_id,
            "layout": pir.naming.describe(),
            "order": pir.order,
            "documents": [d.describe(verbose) for d in pir.ordered()],
        }
    else:
        SESSION.ensure()
        with RUN_LOCK:
            result = PROJECTS.run(pir, verify=verify, resume_from=resume_from, verbose=verbose)
    if pir.advice and (dry_run or verbose):
        result["advice"] = pir.advice
    return _answer(result)


def _answer(result: dict) -> dict:
    """The flat envelope of the plan tools."""
    state = SESSION.state or {}
    GUARD.touch(state.get("document"), state.get("path"))
    return {"ok": result.pop("ok"), "op": "execute_cad_plan", **result}


@tool(connect=False, read_only=True)
def describe_cad_ops(ops: list[str] | None = None):
    """The plan language, straight from its validator. Without arguments: every op by group, one line
    each. With ``ops``: their fields, defaults and an example.

    Args:
        ops: e.g. ``["hole_wizard", "pattern", "view"]``.
    """
    from ..dsl.describe import describe

    data = describe([str(n) for n in ops] if ops else None)
    return (f"{len(data['ops'])} op(s) described." if ops else "All plan ops, by group."), data


def _lookup(results: dict, ref: str):
    head, _, rest = ref.partition(".")
    if head not in results:
        raise R.ToolError(
            "BATCH_REF_INVALID", f"$ref '{ref}' names no earlier call.", hint="Give the earlier call an id."
        )
    value = results[head]
    for part in rest.split(".") if rest else ():
        if isinstance(value, list) and part.lstrip("-").isdigit() and -len(value) <= int(part) < len(value):
            value = value[int(part)]
        elif isinstance(value, dict) and part in value:
            value = value[part]
        else:
            raise R.ToolError("BATCH_REF_INVALID", f"$ref '{ref}': no '{part}' in the earlier result.")
    return value


def _resolve_refs(value, results: dict):
    if isinstance(value, dict):
        if set(value) == {"$ref"} and isinstance(value["$ref"], str):
            return _lookup(results, value["$ref"])
        return {k: _resolve_refs(v, results) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_refs(v, results) for v in value]
    return value


def _batch_call(item, index: int, by_id: dict, entry: dict) -> tuple[dict, list[bytes]]:
    """Run one call of a batch: its envelope and its pictures."""
    try:
        if not isinstance(item, dict) or not isinstance(item.get("tool"), str):
            raise R.ToolError("INVALID_PARAMETER", f"calls[{index}] needs a 'tool' name.")
        name = entry["tool"] = item["tool"]
        if name not in TOOLS or name == "run_batch":
            known = ", ".join(sorted(set(TOOLS) - {"run_batch"}))
            raise R.ToolError(
                "UNKNOWN_TOOL", f"'{name}' is not a tool run_batch can call.", hint=f"Tools: {known}."
            )
        args = item.get("args") or {}
        if not isinstance(args, dict):
            raise R.ToolError("INVALID_PARAMETER", f"calls[{index}].args must be an object.")
        return TOOLS[name](_resolve_refs(args, by_id))
    except R.ToolError as exc:
        return R.from_exception("run_batch", exc), []


def run_batch(calls: list[dict[str, Any]], stop_on_error: bool = True, include_data: bool = True):
    """Run several tools in one round trip, in order. For reads, checks and exports; modelling
    belongs in ``execute_cad_plan``.

    Args:
        calls: ``[{"tool": "analyze_model", "args": {"analysis_type": "faces"}, "id": "f"}, ...]``. A
            later argument can be ``{"$ref": "f.data.faces.0.i"}``, a path into an earlier result.
        stop_on_error: False runs the rest anyway.
        include_data: False returns only what succeeded or failed.
    """
    if not calls:
        raise R.ToolError("MISSING_PARAMETER", "calls is empty.")
    if len(calls) > 200:
        raise R.ToolError("INVALID_PARAMETER", "A batch is limited to 200 calls.", hint="Split it.")
    results: list[dict] = []
    by_id: dict[str, dict] = {}
    pictures: list[bytes] = []
    state = None
    failed = 0
    for index, item in enumerate(calls):
        call_id = str(item.get("id", index)) if isinstance(item, dict) else str(index)
        entry: dict = {"id": call_id}
        payload, drawn = _batch_call(item, index, by_id, entry)
        entry["ok"] = bool(payload.get("ok"))
        if drawn:
            entry["pictures"] = [len(pictures) + n for n in range(1, len(drawn) + 1)]
            pictures.extend(drawn)
        failed += not entry["ok"]
        state = payload.get("state") or state
        # The plan tools answer flat, without message and data.
        flat = {
            k: v for k, v in payload.items() if k not in ("ok", "op", "message", "data", "error", "state")
        }
        if payload.get("message"):
            entry["message"] = payload["message"]
        if not entry["ok"]:
            entry["error"] = payload.get("error")
        if include_data or not entry["ok"]:
            entry.update({"data": payload["data"]} if payload.get("data") else flat)
        by_id[call_id] = payload
        results.append(entry)
        if not entry["ok"] and stop_on_error:
            break
    done = len(results) - failed
    out: dict = {
        "ok": done == len(calls),
        "op": "run_batch",
        "message": f"{done}/{len(calls)} call(s) succeeded.",
    }
    out["results"] = results
    if state is not None:
        out["state"] = state
    return out, pictures


run_batch = tool(connect=False)(run_batch)
