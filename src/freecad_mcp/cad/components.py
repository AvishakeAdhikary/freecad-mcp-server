"""Components of an assembly: what they are called, where they are, and their geometry.

A component is a direct child of the assembly: a link to a one-body part, a container of
links to a part with several bodies, or a link to a sub-assembly. Its face and edge
numbers run from 1 across its bodies, in the same order as in the part file, so number 6
of a one-body part is ``Face6`` there too.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from ..util.result import ToolError
from . import selection
from .session import app, is_type

#: Children of an assembly that are not components.
_NOT_COMPONENTS = (
    "App::DocumentObjectGroup",
    "App::Origin",
    "App::DatumElement",
    "App::LocalCoordinateSystem",
    "App::FeaturePython",
    "Spreadsheet::Sheet",
    "Part::DatumPlane",
    "Part::DatumLine",
    "Part::DatumPoint",
    "Sketcher::SketchObject",
    "TechDraw::DrawPage",
)


def root(doc):
    """The top assembly object of ``doc``, or ``None``."""
    return next(
        (o for o in doc.Objects if is_type(o, "Assembly::AssemblyObject") and not _in_assembly(o)),
        None,
    )


def _in_assembly(obj) -> bool:
    return any(is_type(p, "Assembly::AssemblyObject", "App::Part") for p in obj.InList)


def is_helper(obj) -> bool:
    # A link answers for what it points at, so ask it nothing.
    return not is_type(obj, "App::Link") and bool(getattr(obj, "McpHelper", False))


def is_component(obj) -> bool:
    if is_type(obj, *_NOT_COMPONENTS) or is_helper(obj):
        return False
    return hasattr(obj, "Placement")


def children(container) -> list:
    """Components directly inside an assembly, sub-assembly link or part container."""
    return [o for o in getattr(container, "Group", []) if is_component(o)]


def is_subassembly(obj) -> bool:
    return is_type(obj, "Assembly::AssemblyLink", "Assembly::AssemblyObject")


def leaves(obj, prefix: str = "") -> list[tuple[str, object]]:
    """``(path below the component, object with a shape)`` for everything that carries faces."""
    if is_subassembly(obj) or is_type(obj, "App::Part"):
        out = []
        for child in children(obj):
            out += leaves(child, f"{prefix}{child.Name}.")
        return out
    return [(prefix, obj)]


def linked(obj):
    """The part, body or assembly a component stands for (itself when it is not a link)."""
    found = obj.getLinkedObject(True) if hasattr(obj, "getLinkedObject") else obj
    return found or obj


def source_doc(obj):
    """The document a component's geometry lives in."""
    if is_type(obj, "Assembly::AssemblyLink"):
        return obj.LinkedObject.Document if obj.LinkedObject else obj.Document
    if is_type(obj, "App::Part"):
        inner = leaves(obj)
        return source_doc(inner[0][1]) if inner else obj.Document
    target = linked(obj)
    return _model_of(target) if getattr(target, "McpModel", "") else target.Document


def _model_of(copy):
    """The part file a configured copy (see ``ops.parameters``) was made from."""
    from .host import SESSION
    from .ops import documents

    found = documents.find_document(copy.McpModel)
    if found is None:
        found = documents.load_hidden(SESSION, documents._existing(copy.McpModel))
    return found


def source_path(obj) -> str | None:
    doc = source_doc(obj)
    return doc.FileName or None if doc is not obj.Document else None


def find(assembly, name: str):
    """A component by instance name; ``Sub-1/Pin-1`` reaches into a sub-assembly."""
    parent = assembly
    found = None
    for part in str(name).split("/"):
        found = next((c for c in children(parent) if part in (c.Label, c.Name)), None)
        if found is None:
            return None
        parent = found
    return found


def require(assembly, name: str):
    found = find(assembly, name)
    if found is None:
        raise ToolError(
            "COMPONENT_NOT_FOUND",
            f"No component named '{name}'.",
            hint="Names are instance-numbered, e.g. 'Shaft-1'.",
            details={"components": [c.Label for c in children(assembly)][:50]},
        )
    return found


def top_level(assembly, obj):
    """The component of ``assembly`` that ``obj`` is, or is inside of."""
    for component in children(assembly):
        if component is obj or any(leaf is obj for _path, leaf in leaves(component)):
            return component
    return None


# ---------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------


@dataclass
class ComponentEntity:
    """One face or edge of a component, in the component's own coordinates."""

    index: int
    component: object
    #: Path FreeCAD's joints use, below the component: ``Face6`` or ``Body_1.Face6``.
    sub: str
    shape: object


def local_shape(component, path: str = "", leaf=None):
    """A component's shape (or one leaf's) in the component's own coordinates."""
    import Part

    if not path:
        shape = Part.getShape(component)
        shape.Placement = component.Placement.inverse() * shape.Placement
        return shape
    whole = component.getPlacementOf(path, leaf) if leaf is not None else app().Placement()
    shape = Part.getShape(leaf)
    shape.Placement = component.Placement.inverse() * whole * leaf.Placement.inverse() * shape.Placement
    return shape


def global_shape(component):
    """A component's shape in assembly coordinates, without the assembly's own placement."""
    import Part

    return Part.getShape(component)


def entities(component, noun: str) -> list[ComponentEntity]:
    attribute = "Face" if noun == "face" else "Edge"
    out: list[ComponentEntity] = []
    for path, leaf in leaves(component):
        shape = local_shape(component, path, leaf)
        for number, item in enumerate(getattr(shape, attribute + "s"), start=1):
            out.append(ComponentEntity(len(out) + 1, component, f"{path}{attribute}{number}", item))
    return out


def pick(assembly, spec: dict, precision: int) -> ComponentEntity:
    """The entity ``{"component", "kind", "index"}`` or ``{"component", "kind", "select"}`` names."""
    component = require(assembly, spec.get("component") or "")
    noun = spec.get("kind") or "face"
    if noun not in ("face", "edge"):
        raise ToolError("INVALID_PARAMETER", f"kind must be face or edge, not {noun!r}.")
    found = entities(component, noun)
    index = spec.get("index")
    if index is None and spec.get("select"):
        from .matching import match
        from .ops.analysis import selector_from
        from .resolve import measure

        selector = selector_from(spec["select"])
        describe = selection.face_geometry if noun == "face" else selection.edge_geometry
        described = [(e.index, describe(e.shape, precision)) for e in found]
        reach = measure(selector, {e.index: e.shape for e in found})
        index = match(selector, described, label=f"{component.Label}", measure=reach)[0]
    if isinstance(index, bool) or not isinstance(index, int) or not 1 <= index <= len(found):
        raise ToolError(
            "ENTITY_NOT_FOUND",
            f"'{component.Label}' has no {noun} {index!r}.",
            hint=f"It has {noun}s 1..{len(found)}; analyze_assembly(analysis_type='{noun}s', "
            f"component='{component.Label}') lists them."
            if found
            else "The component has no geometry (is it suppressed?).",
        )
    return found[index - 1]


# ---------------------------------------------------------------------------
# placements as 13 numbers
# ---------------------------------------------------------------------------


def transform_of(component, precision: int = 9) -> list[float]:
    """3x3 rotation row-major, translation in millimetres, scale."""
    m = component.Placement.toMatrix()
    values = [m.A11, m.A12, m.A13, m.A21, m.A22, m.A23, m.A31, m.A32, m.A33, m.A14, m.A24, m.A34, 1.0]
    return selection.rounded(values, precision)


def placement_from(transform) -> object:
    values = [float(v) for v in transform]
    if len(values) not in (12, 13):
        raise ToolError(
            "INVALID_PARAMETER", "transform takes 13 numbers: 3x3 rotation row-major, translation xyz, scale."
        )
    rows = [values[0:3], values[3:6], values[6:9]]
    for i, a in enumerate(rows):
        for j, b in enumerate(rows):
            if abs(sum(x * y for x, y in zip(a, b, strict=True)) - (i == j)) > 1e-4:
                raise ToolError(
                    "INVALID_PARAMETER", "The first nine numbers of transform are not a rotation matrix."
                )
    if len(values) == 13 and not math.isclose(values[12], 1.0, abs_tol=1e-9):
        raise ToolError("UNSUPPORTED_CAPABILITY", "A component cannot be scaled.", hint="Use a scale of 1.")
    fc = app()
    matrix = fc.Matrix(*rows[0], values[9], *rows[1], values[10], *rows[2], values[11], 0, 0, 0, 1)
    if matrix.determinant() < 0:
        raise ToolError(
            "INVALID_PARAMETER", "The rotation mirrors the component, which FreeCAD cannot place."
        )
    return fc.Placement(matrix)


def next_name(assembly, stem: str) -> str:
    """``Shaft-1``, ``Shaft-2``...: the first free instance number."""
    taken = {o.Label for o in assembly.Document.Objects}
    number = 1
    while f"{stem}-{number}" in taken:
        number += 1
    return f"{stem}-{number}"


def file_stem(component) -> str:
    path = source_path(component)
    return Path(path).stem if path else component.Label
