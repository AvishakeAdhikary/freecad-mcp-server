"""Assemblies: components, reading, interference and motion. Mates are in :mod:`.mates`.

Mate entities are chosen by number or by a selector, never by a point in assembly
space: components overlap there. Coordinates from ``analyze_assembly`` are in the
component's own frame, with its transform alongside.
"""

from __future__ import annotations

from pathlib import Path

from ...util.result import ToolError, one_of, require
from .. import components as parts
from .. import selection
from ..session import ASSEMBLY, PART, app, errors_in, is_type, user_path, vector
from ..window import provide
from . import documents
from .exploded import collapse

ANALYSIS_TYPES = {
    "components",
    "components_flat",
    "mates",
    "mate_diagnostics",
    "faces",
    "edges",
    "interference",
    "motion",
}
_MAX_COMPONENTS = 200


# ---------------------------------------------------------------------------
# the assembly object
# ---------------------------------------------------------------------------


def ensure_assembly(doc):
    """The document's top assembly, created with its joint group when missing."""
    found = parts.root(doc)
    if found is None:
        found = doc.addObject("Assembly::AssemblyObject", "Assembly")
        found.Type = "Assembly"
        found.newObject("Assembly::JointGroup", "Joints")
    return found


def assembly_of(session):
    doc = session.require_doc(ASSEMBLY)
    return doc, ensure_assembly(doc)


def joint_group(assembly):
    for obj in assembly.OutList:
        if is_type(obj, "Assembly::JointGroup"):
            return obj
    return assembly.newObject("Assembly::JointGroup", "Joints")


def grounded(assembly) -> dict:
    """component name -> the grounded joint that fixes it."""
    return {
        o.ObjectToGround.Name: o
        for o in joint_group(assembly).Group
        if hasattr(o, "ObjectToGround") and o.ObjectToGround is not None
    }


def set_fixed(assembly, component, fixed: bool) -> None:
    current = grounded(assembly).get(component.Name)
    if fixed and current is None:
        import JointObject

        joint = joint_group(assembly).newObject("App::FeaturePython", "GroundedJoint")
        JointObject.GroundedJoint(joint, component)
        joint.Label = f"Fixed {component.Label}"
        provide(joint, "JointObject", "ViewProviderGroundedJoint")
    elif not fixed and current is not None:
        assembly.Document.removeObject(current.Name)


# ---------------------------------------------------------------------------
# insert_component
# ---------------------------------------------------------------------------


def load(session, file_path: str):
    """The document of a component file, opened in the background when it is not open yet."""
    path = user_path(file_path)
    if not path.is_file():
        raise ToolError(
            "FILE_NOT_FOUND",
            f"No file at '{path}'.",
            hint="The component must exist on disk before it can be inserted.",
        )
    if path.suffix.lower() not in documents.NATIVE:
        raise ToolError(
            "UNSUPPORTED_FORMAT",
            f"A component must be an .FCStd file, not '{path.suffix}'.",
            hint="open_document imports STEP, IGES and meshes; save_document then writes the .FCStd to insert.",
        )
    already = documents.find_document(str(path))
    return already if already is not None else documents.load_hidden(session, path)


def insert_component(
    session,
    file_path: str,
    *,
    position=None,
    configuration=None,
    fixed=None,
    transform=None,
    unit=None,
    converter=None,
) -> dict:
    doc, assembly = assembly_of(session)
    source = load(session, file_path)
    session.activate(doc)
    if source is doc:
        raise ToolError("INVALID_PARAMETER", "An assembly cannot contain itself.")
    documents.stage(doc)
    collapse(assembly)
    first = not parts.children(assembly)
    component = _link(session, assembly, source)
    component.Label = parts.next_name(assembly, Path(source.FileName).stem)
    if configuration:
        from .parameters import configure_component

        configure_component(session, component, configuration)
    doc.recompute()
    if transform:
        component.Placement = parts.placement_from(transform)
    elif position:
        target = vector(converter.points_to_mm(list(position)[:3], unit))
        centre = parts.global_shape(component).BoundBox.Center
        component.Placement.Base = component.Placement.Base + target - centre
    set_fixed(assembly, component, first if fixed is None else bool(fixed))
    doc.recompute()
    problems = [e for e in errors_in(doc) if e["feature"] == component.Label]
    if problems:
        raise ToolError("COMPONENT_FAILED", f"The component could not be inserted: {problems[0]['error']}.")
    return {
        "component": component.Label,
        "file": source.FileName,
        "configuration": configuration or None,
        "fixed": component.Name in grounded(assembly),
        "position": selection.rounded(component.Placement.Base, session.config.precision),
        "transform": parts.transform_of(component),
        "component_count": len(parts.children(assembly)),
    }


def _link(session, assembly, source):
    """Link everything ``source`` contains into ``assembly`` as one component."""
    stem = Path(source.FileName).stem
    if session.doc_type(source) == ASSEMBLY:
        component = assembly.newObject("Assembly::AssemblyLink", stem)
        component.LinkedObject = parts.root(source)
        component.Rigid = True
        return component
    found = selection.results(source)
    if not found:
        raise ToolError(
            "EMPTY_COMPONENT",
            f"'{source.Label}' has no body to insert.",
            hint="Build and save the part first.",
        )
    if len(found) == 1 and found[0].Placement.isIdentity():
        component = assembly.newObject("App::Link", stem)
        component.LinkedObject = found[0]
        return component
    # Several bodies move as one: a container of links, each where it is in the part.
    component = assembly.newObject("App::Part", stem)
    for body in found:
        link = component.newObject("App::Link", body.Name)
        link.LinkedObject = body
        link.Label = f"{body.Label} of {component.Name}"
        link.setExpression("Placement", None)
        link.Placement = body.Placement
    return component


# ---------------------------------------------------------------------------
# analyze_assembly
# ---------------------------------------------------------------------------


def analyze_assembly(
    session, analysis_type: str = "components", *, component=None, options=None, converter=None
) -> dict:
    doc, assembly = assembly_of(session)
    kind = one_of(analysis_type, "analysis_type", ANALYSIS_TYPES)
    if kind in ("mate_diagnostics", "interference", "motion"):
        collapse(assembly)
    if kind in ("components", "components_flat"):
        return _components(session, assembly, kind)
    if kind in ("faces", "edges"):
        return _entities(session, assembly, kind, component)
    if kind == "interference":
        return interference(session, assembly, component)
    from . import mates, motion

    if kind == "mates":
        return mates.list_mates(session, assembly, component)
    if kind == "mate_diagnostics":
        return mates.diagnostics(session, assembly)
    return motion.motion(session, doc, assembly, options, converter)


def _flat(container, prefix: str = "") -> list:
    out = []
    for child in parts.children(container):
        name = f"{prefix}{child.Label}"
        if parts.is_subassembly(child):
            out += _flat(child, f"{name}/")
        else:
            out.append((name, child))
    return out


def _components(session, assembly, kind: str) -> dict:
    fixed = grounded(assembly)
    listed = [(c.Label, c) for c in parts.children(assembly)] if kind == "components" else _flat(assembly)
    entries = []
    for name, obj in listed[:_MAX_COMPONENTS]:
        entry = {
            "name": name,
            "path": parts.source_path(obj),
            "fixed": obj.Name in fixed,
            "transform": parts.transform_of(obj, session.config.precision),
        }
        if getattr(obj, "McpConfiguration", ""):
            entry["configuration"] = obj.McpConfiguration
        if getattr(obj, "SuppressedByMcp", False):
            entry["suppressed"] = True
        if parts.is_subassembly(obj):
            entry["children"] = len(parts.children(obj))
        entries.append(entry)
    out = {
        "component_count": len(listed),
        "components": entries,
        "note": "transform = 3x3 rotation row-major, translation xyz in mm, scale.",
    }
    if len(listed) > len(entries):
        out["truncated"] = f"First {len(entries)} of {len(listed)}."
    return out


def _entities(session, assembly, kind: str, name) -> dict:
    require(name, "component", hint="analyze_assembly(analysis_type='components') lists the names.")
    component = parts.require(assembly, name)
    noun = kind[:-1]
    precision = session.config.precision
    describe = selection.face_geometry if noun == "face" else selection.edge_geometry
    found = parts.entities(component, noun)
    limit = session.config.max_entities
    out = {
        "component": component.Label,
        f"{noun}_count": len(found),
        kind: [{"i": e.index, **describe(e.shape, precision)} for e in found[:limit]],
        "transform": parts.transform_of(component, precision),
        "note": "Coordinates are in the component's own frame. Give 'i' to add_mate as index.",
    }
    if len(found) > limit:
        out["truncated"] = f"First {limit} of {len(found)}."
    return out


# ---------------------------------------------------------------------------
# interference
# ---------------------------------------------------------------------------


def overlaps(components: list, minimum: float = 1e-3) -> list[dict]:
    """Pairs of components whose solids share volume. Touching faces do not count."""
    shapes = [(c, parts.global_shape(c)) for c in components if not getattr(c, "SuppressedByMcp", False)]
    found = []
    for i, (a, shape_a) in enumerate(shapes):
        for b, shape_b in shapes[i + 1 :]:
            if not shape_a.BoundBox.intersect(shape_b.BoundBox):
                continue
            common = shape_a.common(shape_b)
            volume = sum(s.Volume for s in common.Solids)
            if volume > minimum:
                box = common.BoundBox
                found.append(
                    {
                        "components": [a.Label, b.Label],
                        "volume_mm3": round(volume, 4),
                        "center": selection.rounded(box.Center, 4),
                        "size": selection.rounded((box.XLength, box.YLength, box.ZLength), 4),
                    }
                )
    return found


def interference(session, assembly, component=None) -> dict:
    listed = parts.children(assembly)
    found = overlaps(listed)
    if component:
        name = parts.require(assembly, component).Label
        found = [f for f in found if name in f["components"]]
    return {"interference_count": len(found), "interferences": found, "components_checked": len(listed)}


# ---------------------------------------------------------------------------
# edit_feature on mates and components
# ---------------------------------------------------------------------------


def edit(session, action: str, obj, parameters, unit, converter) -> dict | None:
    """Edit a mate or a component; ``None`` when ``obj`` is neither."""
    from . import mates

    doc = obj.Document
    assembly = ensure_assembly(doc)
    if mates.is_mate(obj):
        if action == "inspect":
            return {"action": action, **mates.describe(obj)}
        if action == "modify":
            changed = require(parameters, "parameters", "value, flip, alignment, or an option of the mate.")
            return {"action": action, **mates.modify(session, obj, changed, unit, converter)}
        label = obj.Label
        if action == "delete":
            mates.delete(obj)
        else:
            mates.suppress(obj, action == "suppress")
    elif obj in parts.children(assembly):
        if action in ("inspect", "modify"):
            return _edit_component(session, assembly, obj, action, parameters)
        label = obj.Label
        if action == "delete":
            gone = mates.delete_component(assembly, obj)
            doc.recompute()
            return {
                "action": action,
                "component": label,
                "deleted_mates": gone,
                "component_count": len(parts.children(assembly)),
            }
        if "SuppressedByMcp" not in obj.PropertiesList:
            obj.addProperty(
                "App::PropertyBool", "SuppressedByMcp", "MCP", "Left out of the assembly by edit_feature"
            )
        obj.SuppressedByMcp = action == "suppress"
        obj.Visibility = action != "suppress"
    else:
        return None
    doc.recompute()
    return {"action": action, "feature": label, "component_count": len(parts.children(assembly))}


def _edit_component(session, assembly, component, action: str, parameters) -> dict:
    fixed = component.Name in grounded(assembly)
    if action == "modify":
        unknown = set(parameters or {}) - {"fixed", "transform", "configuration"}
        if unknown or not parameters:
            raise ToolError(
                "INVALID_PARAMETER", "A component takes parameters fixed, transform and configuration."
            )
        if parameters.get("configuration"):
            from .parameters import configure_component

            configure_component(session, component, parameters["configuration"])
        if "fixed" in parameters:
            set_fixed(assembly, component, bool(parameters["fixed"]))
            fixed = bool(parameters["fixed"])
        if parameters.get("transform"):
            wanted = parts.placement_from(parameters["transform"])
            if fixed:
                set_fixed(assembly, component, False)
            component.Placement = wanted
            if fixed:
                set_fixed(assembly, component, True)
        component.Document.recompute()
    return {
        "action": action,
        "component": component.Label,
        "path": parts.source_path(component),
        "fixed": fixed,
        "configuration": getattr(component, "McpConfiguration", "") or None,
        "transform": parts.transform_of(component, session.config.precision),
    }


def solids_of(session, doc) -> list[tuple]:
    """``(object the material is on, shape in assembly coordinates)`` for every part."""
    assembly = parts.root(doc)
    out = []
    for component in parts.children(assembly) if assembly else []:
        if getattr(component, "SuppressedByMcp", False):
            continue
        for path, leaf in parts.leaves(component):
            shape = parts.local_shape(component, path, leaf)
            shape.Placement = component.Placement * shape.Placement
            out.append((parts.linked(leaf), shape))
    return out


# ---------------------------------------------------------------------------
# save_body_as_part
# ---------------------------------------------------------------------------


def save_body_as_part(session, body_index: int, file_path: str) -> dict:
    """Write one solid body of a multi-body part to its own part file, in the same coordinates."""
    source = session.require_doc(PART)
    solids = [b for b in selection.bodies(source) if b.shape.ShapeType == "Solid"]
    entity = selection.by_index(solids, body_index, "body")
    path = user_path(file_path)
    if path.suffix.lower() not in documents.NATIVE:
        path = path.with_suffix(".FCStd")
    if documents.find_document(str(path)) is not None:
        raise ToolError("FILE_IN_USE", f"'{path}' is open.", hint="Close it or choose another name.")
    path.parent.mkdir(parents=True, exist_ok=True)
    fc = app()
    target = fc.newDocument(path.stem, hidden=True)
    try:
        documents.prepare(target, PART)
        solid = target.addObject("Part::Feature", "Solid")
        solid.Shape = entity.shape.copy()
        session.new_body(target, base=solid, label=path.stem)
        target.recompute()
        target.saveAs(str(path))
    finally:
        documents.close(session, target)
        session.activate(source)
    return {
        "path": str(path),
        "body_index": body_index,
        "body_name": entity.obj.Label,
        "source": source.Label,
        "note": "The geometry keeps the source part's coordinates.",
    }
