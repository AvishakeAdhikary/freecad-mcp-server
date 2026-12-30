"""Motion study: drive one mate through a range and report where everything goes.

Uses FreeCAD's own kinematic simulation, so gears, racks, screws, couplers and universal
joints move together. The assembly is put back afterwards unless ``keep`` is set.
"""

from __future__ import annotations

import builtins
import contextlib
import math

from ...util.result import ToolError
from .. import components as parts
from ..options import parse_options
from ..session import find_object

_OPTIONS = {
    "mate": "text",
    "start": "number",
    "end": "number",
    "steps": "int",
    "direction": "text",
    "check_interference": "bool",
    "keep": "bool",
}
#: What each joint can be driven by.
_DRIVES = {"Revolute": ("rotate",), "Slider": ("slide",), "Cylindrical": ("rotate", "slide")}
_MAX_STEPS = 200


@contextlib.contextmanager
def qt_names():
    """FreeCAD's window modules define Qt classes even when headless, but import Qt only with a window."""
    from PySide import QtCore, QtGui

    try:
        from PySide import QtWidgets
    except ImportError:
        QtWidgets = QtGui
    names = {"QtCore": QtCore, "QtGui": QtGui, "QtWidgets": QtWidgets}
    added = [n for n in names if not hasattr(builtins, n)]
    for name in added:
        setattr(builtins, name, names[name])
    try:
        yield
    finally:
        for name in added:
            delattr(builtins, name)


def motion(session, doc, assembly, options, converter) -> dict:
    given = parse_options(options, _OPTIONS, "a motion study", converter, None)
    joint, direction = _driver(doc, assembly, given)
    steps = given.get("steps", 12)
    if not 1 <= steps <= _MAX_STEPS:
        raise ToolError("INVALID_PARAMETER", f"steps runs from 1 to {_MAX_STEPS}.")
    start = given.get("start", 0.0)
    end = given.get("end", 360.0 if direction == "rotate" else 10.0)
    listed = parts.children(assembly)
    before = {o.Name: o.Placement for o in assembly.Group if hasattr(o, "Placement")}
    frames, hits = [], []
    # The solver walks in small moves; only every ``fine``-th position is reported.
    fine = max(1, math.ceil(abs(end - start) / steps / (5.0 if direction == "rotate" else 2.0)))
    simulation = _simulate(assembly, joint, direction, start, end, steps * fine)
    try:
        count = assembly.numberOfFrames()
        if count < steps * fine + 1:
            raise ToolError(
                "MOTION_FAILED",
                f"The mechanism cannot be driven: it stopped after {max(count - 2, 0) // fine} of {steps} steps.",
                hint="Another mate blocks this one, or the range passes a dead point. "
                "analyze_assembly(analysis_type='mate_diagnostics') shows the free motions.",
            )
        for step in range(steps + 1):
            assembly.updateForFrame(count - 1 - (steps - step) * fine)
            value = start + (end - start) * step / steps
            moved = {
                c.Label: parts.transform_of(c, session.config.precision)
                for c in listed
                if not c.Placement.isSame(before[c.Name], 1e-9)
            }
            frame = {"value": round(value, 6), "moved": moved}
            if given.get("check_interference"):
                from .assemblies import overlaps

                found = overlaps(listed)
                if found:
                    frame["interferences"] = found
                    hits.append(round(value, 6))
            frames.append(frame)
    finally:
        for obj in simulation:
            doc.removeObject(obj.Name)
        if not given.get("keep"):
            for name, placement in before.items():
                obj = doc.getObject(name)
                if not obj.Placement.isSame(placement, 1e-12):
                    obj.Placement = placement
        doc.recompute()
    out = {
        "mate": joint.Label,
        "drive": direction,
        "unit": "deg" if direction == "rotate" else "mm",
        "frames": frames,
        "note": "value counts from the current position; transforms are 3x3 rotation, translation in mm, scale.",
    }
    if given.get("check_interference"):
        out["collisions_at"] = hits
    return out


def _driver(doc, assembly, given: dict) -> tuple:
    from .mates import joints_of

    movable = [j for j in joints_of(assembly) if j.JointType in _DRIVES and not j.Suppressed]
    names = [j.Label for j in movable]
    if not given.get("mate"):
        raise ToolError(
            "MISSING_PARAMETER",
            "options.mate names the mate to drive.",
            hint=f"Can be driven: {', '.join(names) or 'none (needs a concentric, hinge or slider mate)'}.",
        )
    joint = find_object(doc, given["mate"])
    if joint not in movable:
        raise ToolError(
            "INVALID_PARAMETER",
            f"'{given['mate']}' cannot be driven.",
            hint=f"Choose from: {', '.join(names) or 'none'}.",
        )
    ways = _DRIVES[joint.JointType]
    direction = given.get("direction") or ways[0]
    if direction not in ways:
        raise ToolError("INVALID_PARAMETER", f"'{joint.Label}' can only {' or '.join(ways)}.")
    return joint, direction


def _simulate(assembly, joint, direction: str, start: float, end: float, steps: int) -> list:
    """Create the temporary simulation; time runs from 0 to 1."""
    import UtilsAssembly

    with qt_names():
        import CommandCreateSimulation as commands
    study = UtilsAssembly.getSimulationGroup(assembly).newObject("App::FeaturePython", "McpMotion")
    commands.Simulation(study)
    study.bTimeEnd = 1.0
    study.cTimeStepOutput = 1.0 / steps
    motion_object = assembly.newObject("App::FeaturePython", "McpDriver")
    first = UtilsAssembly.getJcsGlobalPlc(joint.Placement1, joint.Reference1)
    second = UtilsAssembly.getJcsGlobalPlc(joint.Placement2, joint.Reference2)
    relative = first.inverse() * second
    if direction == "rotate":
        origin, scale, kind = UtilsAssembly.getJointXYAngle(joint), math.pi / 180, "Angular"
    else:
        origin, scale, kind = relative.Base.z, 1.0, "Linear"
    formula = f"{origin + start * scale:.12f} + {(end - start) * scale:.12f}*time"
    commands.Motion(motion_object, kind, [joint, [""]], formula.replace("+ -", "- "))
    study.Group = [motion_object]
    created = [motion_object, study]
    try:
        assembly.generateSimulation(study)
    except Exception:
        for obj in created:
            assembly.Document.removeObject(obj.Name)
        raise
    return created
