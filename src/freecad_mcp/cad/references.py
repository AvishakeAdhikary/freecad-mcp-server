"""Rebuilding without losing the edges that fillets and chamfers stand on.

FreeCAD before 26.3 can give the edges of an extrusion new internal names when it is built again. A
fillet on such an edge then fails with "Invalid edge link", though the edge is still there. The faces
keep their names, so an edge is known by the faces it lies between. If that does not point to exactly
one edge, the reference stays broken and FreeCAD's error is reported.
"""

from __future__ import annotations

_LOST = "?"


def rebuild(doc, force: bool = False) -> int:
    """``doc.recompute()``, and find the edges again that only lost their name. Returns FreeCAD's count."""
    before = {}
    for obj in doc.Objects:
        if obj.isDerivedFrom("PartDesign::DressUp") and obj.Base:
            base, subs = obj.Base
            if not _lost(subs):
                before[obj.Name] = (base.Name, base.Shape, tuple(subs))
    count = doc.recompute(None, True) if force else doc.recompute()
    # One round per feature at most: a repaired fillet can be the base of the next one.
    for _ in range(len(before)):
        if not _restore(doc, before):
            break
        doc.recompute()
    return count


def _restore(doc, before: dict) -> bool:
    done = False
    for name in list(before):
        obj = doc.getObject(name)
        if obj is None or not obj.Base or not _lost(obj.Base[1]):
            continue
        base_name, old, subs = before.pop(name)
        base = obj.Base[0]
        found = same_elements(old, base.Shape, subs) if base.Name == base_name and base.isValid() else None
        if found:
            obj.Base = (base, found)
            done = True
    return done


def _lost(subs) -> bool:
    return any(_LOST in sub for sub in subs)


def same_elements(old, new, subs) -> list[str] | None:
    """The names in ``new`` of the faces and edges ``subs`` of ``old``; ``None`` if one is not certain."""
    old_edges, new_edges = _edges_by_faces(old), _edges_by_faces(new)
    old_names, new_names = old.ElementReverseMap, new.ElementReverseMap
    out = []
    for sub in subs:
        if sub.startswith("Edge"):
            between = next((faces for faces, edges in old_edges.items() if sub in edges), None)
            was, now = old_edges.get(between, []), new_edges.get(between, [])
        else:
            name = str(old_names.get(sub, ""))
            was = [k for k, v in old_names.items() if name and str(v) == name]
            now = [k for k, v in new_names.items() if name and str(v) == name]
        if len(was) != 1 or len(now) != 1:
            return None
        out.append(now[0])
    return out


def _edges_by_faces(shape) -> dict[frozenset, list[str]]:
    """Edge names by the internal names of the faces they lie between."""
    names = shape.ElementReverseMap
    numbers: dict[int, list] = {}
    for number, edge in enumerate(shape.Edges, start=1):
        numbers.setdefault(edge.hashCode(), []).append((number, edge))
    faces: dict[int, set] = {}
    unnamed = set()
    for position, face in enumerate(shape.Faces, start=1):
        name = names.get(f"Face{position}")
        for edge in face.Edges:
            number = next((n for n, e in numbers.get(edge.hashCode(), ()) if e.isSame(edge)), None)
            if number is None:
                continue
            faces.setdefault(number, set()).add(str(name))
            if not name:
                unnamed.add(number)
    out: dict[frozenset, list[str]] = {}
    for number, between in sorted(faces.items()):
        if number not in unnamed:
            out.setdefault(frozenset(between), []).append(f"Edge{number}")
    return out
