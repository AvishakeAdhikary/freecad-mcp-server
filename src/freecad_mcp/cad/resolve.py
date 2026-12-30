"""Turn a selector into face, edge, body or sketch-segment numbers, against the live model.

Reads the candidates, describes them with the same readers ``analyze_model`` uses, and
lets the pure matcher (:mod:`freecad_mcp.cad.matching`) choose.

* ``faces`` / ``edges``: solid bodies. ``of: <feature>`` keeps that feature's faces, or
  the edges around them.
* ``any_faces`` / ``any_edges``: surface bodies too (numbered after the solids, so a
  solid face has the same number in both).
* ``bodies``: solids, then surface bodies; ``of`` keeps the bodies the feature is in.
* ``segments``: the non-construction curves of the sketch named by ``of``.
"""

from __future__ import annotations

from ..util.plan_errors import DslError
from . import selection
from .matching import Selector, match
from .session import app, find_object


def resolve(session, selector: Selector, features: dict[str, str], *, label: str) -> list[int]:
    doc = session.active_doc()
    precision = session.config.precision
    if selector.kind == "segments":
        return _segments(doc, selector, features, precision, label)
    if selector.kind == "bodies":
        return _bodies(doc, selector, features, precision, label)

    wants_faces = selector.kind in ("faces", "any_faces")
    sheets = selector.kind.startswith("any_")
    everything = (selection.faces if wants_faces else selection.edges)(doc, sheets)
    if selector.index is not None:
        return match(selector, [(e.index, {}) for e in everything], label=label)
    if selector.of:
        feature = _feature(doc, selector, features, label)
        chosen = selection.of_feature(feature, everything if wants_faces else selection.faces(doc, sheets))
        if not wants_faces:
            chosen = selection.edges_of_faces(chosen, everything)
        everything = chosen
    if not wants_faces:
        everything = selection.without_seams(everything)
    describe = selection.face_geometry if wants_faces else selection.edge_geometry
    described = [(e.index, describe(e.shape, precision)) for e in everything]
    return match(
        selector, described, label=label, measure=measure(selector, {e.index: e.shape for e in everything})
    )


def measure(selector: Selector, shapes: dict):
    """``index -> distance`` from the selector's ``near`` point to one of ``shapes``."""
    if selector.near is None:
        return None
    import Part

    point = Part.Vertex(app().Vector(*selector.near))
    return lambda index: shapes[index].distToShape(point)[0]


def _feature(doc, selector: Selector, features: dict[str, str], label: str):
    found = find_object(doc, features.get(selector.of) or selector.of)
    if found is None:
        raise DslError(
            "SELECTOR_NO_MATCH",
            f"{label}: feature '{selector.of}' is not in the model.",
            hint="It may have failed, been renamed or been deleted; analyze_model(features) lists the tree.",
        )
    return found


def _bodies(doc, selector: Selector, features: dict[str, str], precision: int, label: str) -> list[int]:
    everything = selection.bodies(doc)
    if selector.index is None and selector.of:
        feature = _feature(doc, selector, features, label)
        owners = {e.obj.Name for e in selection.of_feature(feature, selection.faces(doc, True))}
        everything = [b for b in everything if b.obj.Name in owners]
    described = [(b.index, selection.body_geometry(b, precision)) for b in everything]
    return match(
        selector, described, label=label, measure=measure(selector, {b.index: b.shape for b in everything})
    )


def _segments(doc, selector: Selector, features: dict[str, str], precision: int, label: str) -> list[int]:
    from .ops.sketches import segments

    if not selector.of:
        raise DslError(
            "DSL_SELECTOR_INVALID",
            f"{label}: a segments selector needs of: <sketch id>.",
            hint="Name the sketch (sketch or sketch3d op) whose segments to pick.",
        )
    found = segments(_feature(doc, selector, features, label))
    candidates = [(i, selection.edge_geometry(edge, precision)) for i, edge in found]
    return match(selector, candidates, label=label, measure=measure(selector, dict(found)))
