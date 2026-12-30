"""Read-only inspection: topology with stable numbers, mass, measurements, sections, comparison."""

from __future__ import annotations

import math

from ...util.result import ToolError, one_of
from .. import selection
from ..matching import match, matches_axis
from ..session import app, body_of, find_object, is_type, require_gui, require_object, status_text, vector

ANALYSIS_TYPES = (
    "summary",
    "mass_properties",
    "geometry",
    "bodies",
    "faces",
    "edges",
    "any_faces",
    "any_edges",
    "features",
    "sketch",
    "configurations",
    "measure",
    "section",
    "check",
)
_KINDS = {
    "faces": ("faces", False),
    "edges": ("edges", False),
    "any_faces": ("faces", True),
    "any_edges": ("edges", True),
}
_INTERNAL = ("App::Origin", "App::Plane", "App::Line", "App::Point", "App::DocumentObjectGroup")


def analyze_model(
    session, analysis_type="summary", *, name=None, near=None, limit=None, axis=None, unit=None, converter=None,
    references=None, plane=None,
) -> dict:  # fmt: skip
    doc = session.active_doc()
    kind = one_of(analysis_type, "analysis_type", set(ANALYSIS_TYPES))
    if kind in _KINDS:
        return _entities(session, doc, kind, near, limit, axis, unit, converter)
    if kind == "sketch":
        return _sketch(session, doc, name)
    if kind == "features":
        return _features(session, doc)
    if kind == "bodies":
        found = selection.bodies(doc)
        precision = session.config.precision
        return {
            "body_count": len(found),
            "bodies": [{"i": b.index, **selection.body_geometry(b, precision)} for b in found],
        }
    if kind == "configurations":
        from .documents import list_configurations

        return list_configurations(session)
    if kind == "geometry":
        vertices = sum(len(o.Shape.Vertexes) for o in selection.results(doc))
        summary = selection.body_summary(doc)
        return {
            "body_count": summary["bodies"],
            "surface_body_count": summary.get("surface_bodies", 0),
            "face_count": summary["faces"],
            "edge_count": summary["edges"],
            "vertex_count": vertices,
        }
    if kind == "measure":
        return measure(session, doc, references, unit, converter)
    if kind == "section":
        return _section(session, doc, plane, unit, converter)
    if kind == "check":
        return _check(doc)
    out = _mass(session, doc, summary=kind == "summary")
    if kind == "summary":
        from .comments import comments

        waiting = sum(c.McpStatus == "open" for c in comments(doc))
        if waiting:
            out["open_comments"] = waiting
    return out


# ---------------------------------------------------------------------------
# faces and edges
# ---------------------------------------------------------------------------


def _entities(session, doc, kind: str, near, limit, axis, unit, converter) -> dict:
    noun, sheets = _KINDS[kind]
    entities = (selection.faces if noun == "faces" else selection.edges)(doc, sheets)
    describe = selection.face_geometry if noun == "faces" else selection.edge_geometry
    precision = session.config.precision
    total = len(entities)
    several = len({e.obj.Name for e in entities}) > 1
    ranked = [(None, e) for e in entities]
    if near is not None:
        import Part

        vertex = Part.Vertex(vector(converter.points_to_mm(near, unit)))
        ranked = sorted(((e.shape.distToShape(vertex)[0], e) for e in entities), key=lambda pair: pair[0])
    out: list[dict] = []
    cap = int(limit) if limit and near is not None else session.config.max_entities
    truncated = False
    for distance, entity in ranked:
        geometry = describe(entity.shape, precision)
        if axis is not None and not matches_axis(geometry, noun, [float(v) for v in axis], 0.02):
            continue
        if len(out) >= cap:
            truncated = near is None
            break
        entry = {"i": entity.index, **geometry}
        if several:
            entry["body"] = entity.obj.Label
        if distance is not None:
            entry["distance"] = round(distance, precision)
        out.append(entry)
    result = {f"{noun[:-1]}_count": total, noun: out, "unit": "mm"}
    if truncated:
        result["truncated"] = f"First {cap} of {total}. Use near, axis or select to narrow it."
    return result


def select_entities(session, analysis_type: str, select: dict, *, unit=None, converter=None) -> dict:
    """Resolve a plan-language selector (already parsed by the server) to numbers."""
    from ..resolve import resolve

    selector = selector_from(select)
    indices = resolve(session, selector, {}, label="select")
    doc = session.active_doc()
    precision = session.config.precision
    if selector.kind in _KINDS:
        noun, sheets = _KINDS[selector.kind]
        entities = (selection.faces if noun == "faces" else selection.edges)(doc, sheets)
        describe = selection.face_geometry if noun == "faces" else selection.edge_geometry
        chosen = [{"i": i, **describe(entities[i - 1].shape, precision)} for i in indices[:50]]
        return {"indices": indices, "entities": chosen}
    return {"indices": indices}


def selector_from(data: dict):
    from ..matching import Selector

    fields = dict(data)
    for key in ("axis", "near"):
        if fields.get(key) is not None:
            fields[key] = tuple(fields[key])
    return Selector(**fields)


# ---------------------------------------------------------------------------
# tree and sketches
# ---------------------------------------------------------------------------


def _features(session, doc) -> dict:
    from . import cam
    from .comments import comments
    from .features import dimensions_of

    if session.doc_type(doc) == "ASSEMBLY":
        from .assemblies import analyze_assembly

        mates = analyze_assembly(session, "mates")
        found = analyze_assembly(session, "components")
        return {
            "feature_count": found["component_count"] + mates["mate_count"],
            "components": [{k: c[k] for k in ("name", "path", "fixed")} for c in found["components"]],
            "mates": mates["mates"],
        }
    listed = []
    # An analysis or a CAM job is one entry; its many parts are its own business.
    inside = {o.Name for study in doc.Objects if is_type(study, "Fem::FemAnalysis") for o in study.Group}
    for job in doc.Objects:
        if job.TypeId.startswith("Path::") and hasattr(job, "Operations"):
            inside |= {o.Name for o in cam.members(job)}
    inside |= {c.Name for c in comments(doc)}
    for obj in doc.Objects:
        hidden = is_type(obj, *_INTERNAL) and not is_type(obj, "Fem::FemAnalysis")
        if hidden or obj.Label.endswith("_Region") or obj.Name in inside:
            continue
        entry: dict = {"name": obj.Label, "type": obj.TypeId.replace("Python", "")}
        body = body_of(obj)
        if body is not None:
            entry["body"] = body.Label
            if body.Tip is obj:
                entry["tip"] = True
        if getattr(obj, "Suppressed", False) or getattr(obj, "SuppressedByMcp", False):
            entry["suppressed"] = True
        if not obj.isValid():
            entry["error"] = status_text(obj)
        dimensions = (
            [{k: v for k, v in d.items() if k != "path"} for d in dimensions_of(obj)]
            if not is_type(obj, "PartDesign::Body")
            else []
        )
        if dimensions:
            entry["dimensions"] = dimensions
        listed.append(entry)
    return {"feature_count": len(listed), "features": listed}


def _sketch(session, doc, name) -> dict:
    from . import sketches

    sketch = sketches.require_sketch_named(doc, name) if name else session.require_sketch(doc)
    precision = session.config.precision
    items = []
    for i, geometry in enumerate(sketch.Geometry):
        entry: dict = {"i": i + 1, "type": geometry.TypeId.replace("Part::Geom", "").lower()}
        if sketch.getConstruction(i):
            entry["construction"] = True
        for key, attribute in (
            ("start", "StartPoint"),
            ("end", "EndPoint"),
            ("center", "Center"),
            ("radius", "Radius"),
        ):
            value = getattr(geometry, attribute, None)
            if value is not None:
                entry[key] = selection.rounded(value if key == "radius" else [value.x, value.y], precision)
        if geometry.TypeId == "Part::GeomPoint":
            entry["at"] = selection.rounded([geometry.X, geometry.Y], precision)
        items.append(entry)
    wires = sketch.Shape.Wires if not sketch.Shape.isNull() else []
    return {
        "sketch": sketch.Label,
        "frame": sketches._frame(sketch, precision),
        "segment_count": len(items),
        "segments": items,
        "constraint_count": sketch.ConstraintCount,
        "fully_defined": sketches._defined(sketch),
        "closed": bool(wires) and all(w.isClosed() for w in wires),
        "unit": "mm",
    }


# ---------------------------------------------------------------------------
# mass, measure, section, check
# ---------------------------------------------------------------------------


def _mass(session, doc, summary: bool) -> dict:
    from .features import density_of

    precision = session.config.precision
    if session.doc_type(doc) == "ASSEMBLY":
        from .assemblies import solids_of

        owners = solids_of(session, doc)
    else:
        owners = [(o, o.Shape) for o in selection.results(doc)]
    if not owners:
        return {"empty": True, "body_count": 0, "features": len(doc.Objects)}
    volume = area = mass = 0.0
    moment = app().Vector()
    box = app().BoundBox()
    known = True
    for obj, shape in owners:
        box.add(shape.BoundBox)
        area += shape.Area
        density = density_of(obj)
        for solid in shape.Solids:
            volume += solid.Volume
            moment += solid.CenterOfMass * solid.Volume
            mass += solid.Volume * 1e-9 * (density or 0)
        known = known and bool(density)
    out: dict = {}
    if summary:
        if session.doc_type(doc) == "ASSEMBLY":
            out["parts"] = len(owners)
        else:
            out.update(selection.body_summary(doc))
        materials = sorted(
            {getattr(o.ShapeMaterial, "Name", "") for o, _ in owners if hasattr(o, "ShapeMaterial")}
        )
        out["material"] = materials[0] if len(materials) == 1 else materials
    out["volume_mm3"] = round(volume, precision)
    out["area_mm2"] = round(area, precision)
    if volume:
        out["center_of_mass"] = selection.rounded(moment * (1 / volume), precision)
    if known and mass:
        out["mass_kg"] = round(mass, 9)
    else:
        out["mass_note"] = "No density: assign a material with set_material for mass."
    out["bounding_box"] = {
        "min": selection.rounded([box.XMin, box.YMin, box.ZMin], precision),
        "max": selection.rounded([box.XMax, box.YMax, box.ZMax], precision),
        "size": selection.rounded([box.XLength, box.YLength, box.ZLength], precision),
    }
    if not summary and len(owners) == 1 and len(owners[0][1].Solids) == 1:
        solid = owners[0][1].Solids[0]
        matrix = solid.MatrixOfInertia
        out["inertia_mm5"] = [[round(matrix.A[r * 4 + c], 3) for c in range(3)] for r in range(3)]
    return out


def _measured(doc, reference, unit, converter):
    """One side of a measurement: ``{face|edge|body: i}``, ``{point: [x,y,z]}`` or a name."""
    import Part

    if isinstance(reference, str):
        shape = Part.getShape(require_object(doc, reference))
        return shape, reference
    if isinstance(reference, dict) and len(reference) == 1:
        key, value = next(iter(reference.items()))
        if key in ("face", "edge", "body"):
            pool = {"face": selection.faces, "edge": selection.edges}.get(key)
            entities = pool(doc, True) if pool else selection.bodies(doc)
            return selection.by_index(entities, value, key).shape, f"{key} {value}"
        if key == "point":
            return Part.Vertex(vector(converter.points_to_mm(value, unit))), "point"
    raise ToolError(
        "INVALID_PARAMETER",
        f"Cannot measure {reference!r}.",
        hint='Use {"face": 3}, {"edge": 5}, {"body": 1}, {"point": [x, y, z]} or a feature name.',
    )


def _direction_of(shape):
    if shape.ShapeType == "Face" and shape.Surface.TypeId == "Part::GeomPlane":
        return selection.normal_at(shape, shape.CenterOfMass), "face"
    if shape.ShapeType == "Face" and hasattr(shape.Surface, "Axis"):
        return shape.Surface.Axis, "axis"
    if shape.ShapeType == "Edge":
        curve = shape.Curve
        if hasattr(curve, "Axis"):
            return curve.Axis, "axis"
        if hasattr(curve, "Direction"):
            return curve.Direction, "axis"
    return None, None


def measure(session, doc, references, unit, converter) -> dict:
    if not isinstance(references, list) or not 1 <= len(references) <= 2:
        raise ToolError(
            "MISSING_PARAMETER",
            "measure needs references: one or two items.",
            hint='[{"face": 1}, {"face": 4}]',
        )
    precision = session.config.precision
    sides = [_measured(doc, r, unit, converter) for r in references]
    first, label = sides[0]
    if len(sides) == 1:
        out = {
            "of": label,
            "area_mm2": round(first.Area, precision),
            "length_mm": round(first.Length, precision),
        }
        if first.ShapeType == "Edge":
            out = {"of": label, **selection.edge_geometry(first, precision)}
        elif first.ShapeType == "Face":
            out = {"of": label, **selection.face_geometry(first, precision)}
        elif first.Solids:
            out["volume_mm3"] = round(first.Volume, precision)
        return out
    second, other = sides[1]
    distance, pairs, _ = first.distToShape(second)
    out = {"between": [label, other], "distance_mm": round(distance, precision)}
    if pairs:
        out["closest_points"] = [selection.rounded(p, precision) for p in pairs[0]]
        out["delta"] = selection.rounded(pairs[0][1] - pairs[0][0], precision)
    (a, kind_a), (b, kind_b) = _direction_of(first), _direction_of(second)
    if a is not None and b is not None:
        angle = math.degrees(a.getAngle(b))
        angle = min(angle, 180 - angle)
        out["angle_deg"] = round(90 - angle if kind_a != kind_b else angle, 6)
        if (
            kind_a == kind_b == "axis"
            and angle < 1e-6
            and hasattr(getattr(first, "Surface", first), "Center")
        ):
            centre = getattr(getattr(second, "Surface", second), "Center", None)
            if centre is not None:
                out["axis_distance_mm"] = round(centre.distanceToLine(first.Surface.Center, a), precision)
    return out


def section_plane(doc, plane, unit, converter) -> tuple:
    """``(normal, point)`` of ``"front"``, ``{"plane", "offset"}`` or ``{"normal", "point"}``."""
    from .sketches import plane_placement

    spec = {"plane": plane} if isinstance(plane, str) else dict(plane or {})
    if spec.get("plane"):
        placement, _ = plane_placement(doc, spec["plane"])
        normal = placement.Rotation.multVec(app().Vector(0, 0, 1))
        point = placement.Base + normal * converter.to_mm(spec.get("offset", 0.0), unit)
    elif spec.get("normal") and spec.get("point"):
        normal = vector(spec["normal"]).normalize()
        point = vector(converter.points_to_mm(spec["point"], unit))
    else:
        raise ToolError(
            "MISSING_PARAMETER", 'section needs plane: "front", {"plane", "offset"} or {"normal", "point"}.'
        )
    return normal, point


def _section(session, doc, plane, unit, converter) -> dict:
    """The cross-section at a plane: ``{"plane": "front", "offset": 5}`` or ``{"normal", "point"}``."""
    normal, point = section_plane(doc, plane, unit, converter)
    import Part

    area, wires, box = 0.0, 0, app().BoundBox()
    for obj in selection.results(doc, sheets=False):
        for solid in obj.Shape.Solids:
            found = solid.slice(normal, normal.dot(point))
            if not found:
                continue
            face = Part.makeFace(found, "Part::FaceMakerBullseye")
            area += face.Area
            wires += len(found)
            box.add(face.BoundBox)
    precision = session.config.precision
    if not wires:
        return {"section_area_mm2": 0.0, "note": "The plane misses the model."}
    return {
        "section_area_mm2": round(area, precision),
        "loops": wires,
        "bounding_box": {
            "min": selection.rounded([box.XMin, box.YMin, box.ZMin], precision),
            "max": selection.rounded([box.XMax, box.YMax, box.ZMax], precision),
        },
    }


def _check(doc) -> dict:
    """Geometry validity: invalid shapes, open shells and failed features."""
    from ..session import errors_in

    problems = []
    for obj in selection.results(doc):
        shape = obj.Shape
        if not shape.isValid():
            try:
                shape.check(True)
                reason = "invalid geometry"
            except Exception as exc:  # noqa: BLE001 - the message is the diagnosis
                reason = str(exc).strip()
            problems.append({"body": obj.Label, "problem": reason[:500]})
        for solid in shape.Solids:
            if not solid.isClosed():
                problems.append({"body": obj.Label, "problem": "the solid has an open shell"})
            if solid.Volume <= 0:
                problems.append({"body": obj.Label, "problem": "the solid is inside out"})
    return {
        "valid": not problems and not errors_in(doc),
        "problems": problems,
        "feature_errors": errors_in(doc),
    }


# ---------------------------------------------------------------------------
# the user's selection, comparison
# ---------------------------------------------------------------------------


def get_selection(session) -> dict:
    window = require_gui("Reading the user's selection")
    doc = session.active_doc()
    precision = session.config.precision
    all_faces, all_edges = selection.faces(doc, True), selection.edges(doc, True)
    out = []
    for picked in window.Selection.getSelectionEx(doc.Name, 0):
        for path, point in zip(picked.SubElementNames or [""], [*picked.PickedPoints, *[None] * 100]):
            obj, element = _picked(picked.Object, path)
            entry: dict = {"object": obj.Label, "element": element or None}
            pool = (
                all_faces if element.startswith("Face") else all_edges if element.startswith("Edge") else []
            )
            match_ = next((e for e in pool if e.sub == element and _shows(e.obj, obj)), None)
            if match_ is not None:
                faces = element.startswith("Face")
                entry["kind"], entry["i"] = ("face" if faces else "edge"), match_.index
                reader = selection.face_geometry if faces else selection.edge_geometry
                entry.update(reader(match_.shape, precision))
            if point is not None:
                entry["picked_at"] = selection.rounded(point, precision)
            out.append(entry)
    return {"selected_count": len(out), "selection": out}


def _picked(root, path: str):
    parts = path.split(".")
    element = parts[-1] if parts and parts[-1][:4] in ("Face", "Edge", "Vert") else ""
    obj = root
    names = [p for p in parts[: len(parts) - 1] if p and not p.startswith(";")]
    for name in names:
        found = obj.Document.getObject(name)
        obj = found or obj
    return obj, element


def _shows(result, picked) -> bool:
    if result is picked:
        return True
    return is_type(result, "PartDesign::Body") and result.Tip is picked


def compare_documents(
    session, document_a: str, document_b: str, *, volume_tolerance_percent=1.0, area_tolerance_percent=1.0
) -> dict:
    from . import documents

    opened: list = []
    before = app().ActiveDocument
    sides = []
    try:
        for name in (document_a, document_b):
            doc = documents.find_document(name)
            if doc is None:
                known = {d.Name for d in documents.user_documents()}
                documents.open_document(session, name)
                doc = app().ActiveDocument
                if doc.Name not in known:
                    opened.append(doc)
            sides.append(_profile_of(session, doc))
    finally:
        closed = [d.Label for d in opened]
        for doc in opened:
            documents.close(session, doc)
        documents._close_unused(session)
        if before is not None and before.Name in app().listDocuments():
            session.activate(before)
    a, b = sides
    volume = _delta(a["volume_mm3"], b["volume_mm3"])
    area = _delta(a["area_mm2"], b["area_mm2"])
    topology = all(a[k] == b[k] for k in ("bodies", "faces", "edges"))
    boxes = max((abs(x - y) for x, y in zip(sorted(a["size"]), sorted(b["size"]))), default=0.0)
    out = {
        "passed": abs(volume) <= volume_tolerance_percent and abs(area) <= area_tolerance_percent,
        "topology_matches": topology,
        "volume_delta_percent": round(volume, 4),
        "area_delta_percent": round(area, 4),
        "largest_size_difference_mm": round(boxes, 6),
        "a": a,
        "b": b,
    }
    if closed:
        out["closed_after_compare"] = closed
    return out


def _profile_of(session, doc) -> dict:
    data = _mass(session, doc, summary=False)
    if data.get("empty"):
        raise ToolError("NO_SOLID_BODY", f"'{doc.Label}' has nothing to compare.")
    if session.doc_type(doc) == "ASSEMBLY":
        import Part

        whole = [
            Part.getShape(o) for o in doc.Objects if is_type(o, "Assembly::AssemblyObject") and not o.InList
        ]
        counts = {
            "bodies": sum(len(s.Solids) for s in whole),
            "faces": sum(len(s.Faces) for s in whole),
            "edges": sum(len(s.Edges) for s in whole),
        }
    else:
        summary = selection.body_summary(doc)
        counts = {k: summary[k] for k in ("bodies", "faces", "edges")}
    return {
        "document": doc.Label,
        **counts,
        "volume_mm3": data["volume_mm3"],
        "area_mm2": data["area_mm2"],
        "size": data["bounding_box"]["size"],
    }


def _delta(a: float, b: float) -> float:
    if a == 0:
        return 0.0 if b == 0 else 100.0
    return 100.0 * (b - a) / abs(a)


def find(doc, name):
    return find_object(doc, name)


__all__ = ["analyze_model", "compare_documents", "get_selection", "match", "measure", "select_entities"]
