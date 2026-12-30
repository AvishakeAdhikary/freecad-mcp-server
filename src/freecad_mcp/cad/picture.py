"""Pictures of the model: what is in them, from where, and what is written on them."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..util.result import ToolError, one_of
from . import components, looks, raster, selection
from .session import app, is_type

#: Direction of sight and the direction that points up in the picture.
VIEWS = {
    "front": ((0, 1, 0), (0, 0, 1)),
    "back": ((0, -1, 0), (0, 0, 1)),
    "top": ((0, 0, -1), (0, 1, 0)),
    "bottom": ((0, 0, 1), (0, -1, 0)),
    "right": ((-1, 0, 0), (0, 0, 1)),
    "left": ((1, 0, 0), (0, 0, 1)),
    "isometric": ((-1, 1, -1), (0, 0, 1)),
    "isometric_back": ((1, -1, -1), (0, 0, 1)),
    "isometric_below": ((-1, 1, 1), (0, 0, 1)),
    "dimetric": ((-0.3335, 0.8819, -0.3333), (0, 0, 1)),
    "trimetric": ((-0.4841, 0.7747, -0.4067), (0, 0, 1)),
}
STYLES = ("shaded_edges", "shaded", "wireframe", "hidden_line", "xray")
LABELS = ("none", "faces", "edges", "components")
#: Soft, clearly different colours for the parts of an assembly nobody coloured.
_PALETTE = (
    (0.62, 0.73, 0.86), (0.93, 0.76, 0.55), (0.66, 0.82, 0.66), (0.86, 0.65, 0.65), (0.77, 0.70, 0.86),
    (0.90, 0.86, 0.60), (0.60, 0.82, 0.82), (0.88, 0.71, 0.82), (0.75, 0.75, 0.70), (0.70, 0.62, 0.55),
)  # fmt: skip
_CUT = (0.86, 0.42, 0.30)
_MAX_LABELS = 150
PAPER = ((0.97, 0.98, 0.99), (0.80, 0.85, 0.91))


@dataclass
class Item:
    """One body or component shape, placed where it is seen."""

    shape: object
    look: dict
    fallback: tuple = looks.PLAIN["color"]
    first_face: int = 1
    first_edge: int = 1
    number: int = 0
    cut: bool = False


@dataclass
class Model:
    items: list[Item] = field(default_factory=list)
    surfaces: list = field(default_factory=list)
    lines: list = field(default_factory=list)
    legend: dict = field(default_factory=dict)

    def points(self):
        import numpy as np

        parts = [s.points for s in self.surfaces if len(s.points)] + [
            ln.points for ln in self.lines if len(ln.points)
        ]
        return np.concatenate(parts) if parts else np.zeros((0, 3))


# ---------------------------------------------------------------------------
# what is shown
# ---------------------------------------------------------------------------


def collect(doc, only: list[str] | None = None, hidden: tuple = ()) -> Model:
    """Everything visible in a part or assembly document."""
    assembly = components.root(doc)
    model = Model()
    if assembly is not None and components.children(assembly):
        _assembly_items(assembly, model, only, hidden)
    else:
        face = edge = 1
        for obj in selection.results(doc):
            shape = obj.Shape
            if _wanted(obj, only, hidden):
                model.items.append(
                    Item(shape, looks.look_of(obj, len(shape.Faces)), first_face=face, first_edge=edge)
                )
            face, edge = face + len(shape.Faces), edge + len(shape.Edges)
    for obj in doc.Objects:
        if is_type(obj, "Mesh::Feature") and _wanted(obj, only, hidden):
            _add_mesh(model, obj)
        elif is_type(obj, "Image::ImagePlane") and _wanted(obj, only, hidden):
            _add_image(model, obj)
    if not model.items and not model.surfaces:
        _add_sketches(model, doc)
    return model


def _wanted(obj, only, hidden) -> bool:
    if obj.Name in hidden or obj.Label in hidden:
        return False
    return not only or obj.Label in only or obj.Name in only


def _assembly_items(assembly, model: Model, only, hidden) -> None:
    unknown = set(only or []) - {n for c in components.children(assembly) for n in (c.Label, c.Name)}
    if unknown:
        components.require(assembly, sorted(unknown)[0])
    sources: dict[str, tuple] = {}
    for number, component in enumerate(components.children(assembly), start=1):
        path = components.source_path(component) or component.Name
        color = sources.setdefault(path, _PALETTE[len(sources) % len(_PALETTE)])
        if (
            not _wanted(component, only, hidden)
            or not component.Visibility
            or getattr(component, "SuppressedByMcp", False)
        ):
            continue
        model.legend[str(number)] = component.Label
        whole = looks.look_of(component, 0)["all"] if is_type(component, "App::Link") else None
        face = edge = 1
        for inner, leaf in components.leaves(component):
            shape = components.local_shape(component, inner, leaf)
            count, edges = len(shape.Faces), len(shape.Edges)
            shape.Placement = component.Placement * shape.Placement
            look = {"all": whole, "faces": {}} if whole else looks.look_of(components.linked(leaf), count)
            model.items.append(Item(shape, look, color, face, edge, number))
            face, edge = face + count, edge + edges


def _add_mesh(model: Model, obj) -> None:
    import numpy as np

    points, facets = obj.Mesh.Topology
    points = np.array([(p.x, p.y, p.z) for p in points], float).reshape(-1, 3)
    triangles = np.array(facets, int).reshape(-1, 3)
    corner = points[triangles]
    flat = np.cross(corner[:, 1] - corner[:, 0], corner[:, 2] - corner[:, 0])
    model.surfaces.append(
        raster.Surface(corner.reshape(-1, 3), np.arange(len(triangles) * 3).reshape(-1, 3), np.repeat(flat, 3, axis=0),
                       (looks.look_of(obj, 0)["all"] or looks.PLAIN)["color"])
    )  # fmt: skip


def _add_image(model: Model, obj) -> None:
    """A decal: its picture, a hair above the face it lies on."""
    import numpy as np

    texture = read_image(obj.ImageFile)
    if texture is None:
        return
    w, h = obj.XSize.Value / 2, obj.YSize.Value / 2
    lift = max(w, h) * 1e-3 + 1e-3
    corners = [
        obj.getGlobalPlacement().multVec(app().Vector(x, y, lift))
        for x, y in ((-w, -h), (w, -h), (w, h), (-w, h))
    ]
    normal = obj.getGlobalPlacement().Rotation.multVec(app().Vector(0, 0, 1))
    model.surfaces.append(
        raster.Surface(
            np.array([tuple(c) for c in corners]), np.array([(0, 1, 2), (0, 2, 3)]), np.array([tuple(normal)] * 4),
            shine=0.05, texture=texture, uv=np.array([(0, 1), (1, 1), (1, 0), (0, 0)], float),
        )
    )  # fmt: skip


def _add_sketches(model: Model, doc) -> None:
    for obj in doc.Objects:
        if is_type(obj, "Sketcher::SketchObject", "Part::Part2DObject") and not components.is_helper(obj):
            for edge in obj.Shape.Edges:
                model.lines.append(raster.Line(_polyline(edge, 0.05), (0.1, 0.25, 0.7), 1.5, on_top=True))


def read_image(path: str, largest: int = 1024):
    """An image file as rows x columns x 4 between 0 and 1, or ``None``."""
    import numpy as np

    if not path:
        return None
    try:
        from PIL import Image

        with Image.open(path) as image:
            image.thumbnail((largest, largest))
            return np.asarray(image.convert("RGBA"), float) / 255
    except (ImportError, OSError):
        return None


# ---------------------------------------------------------------------------
# shapes to triangles and lines
# ---------------------------------------------------------------------------


def _polyline(edge, deflection: float) -> list:
    if edge.isNull() or edge.Length < 1e-9 or edge.Degenerated:
        return []
    try:
        found = edge.discretize(Deflection=deflection)
    except Exception:  # noqa: BLE001 - an edge without a curve cannot be drawn
        return []
    return [tuple(p) for p in found]


def _triangulate(item: Item, deflection: float, style: str) -> list:
    """The faces of a shape, one surface per different look."""
    import numpy as np

    groups: dict[tuple, list] = {}
    whole = item.look.get("all") or {**looks.PLAIN, "color": item.fallback}
    for number, face in enumerate(item.shape.Faces, start=1):
        points, triangles = face.tessellate(deflection)
        if not triangles:
            continue
        look = item.look.get("faces", {}).get(number) or whole
        if item.cut and face_is_cut(item, face):
            look = {**whole, "color": _CUT, "shine": 0.0}
        p = np.array([tuple(v) for v in points], float)
        t = np.array(triangles, int)
        a, b, c = p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]
        flat = np.cross(b - a, c - a)
        normals = np.zeros_like(p)
        for corner in range(3):
            np.add.at(normals, t[:, corner], flat)
        shown = number + item.first_face - 1
        key = (tuple(look["color"]), look.get("transparency", 0.0), look.get("shine", 0.25))
        groups.setdefault(key, []).append((p, t, normals, np.full(len(t), shown)))
    out = []
    for (color, transparency, shine), found in groups.items():
        offsets = np.cumsum([0, *(len(f[0]) for f in found)])
        surface = raster.Surface(
            np.concatenate([f[0] for f in found]),
            np.concatenate([f[1] + o for f, o in zip(found, offsets, strict=False)]),
            np.concatenate([f[2] for f in found]),
            color, 1.0 - transparency, shine, np.concatenate([f[3] for f in found]),
        )  # fmt: skip
        if style == "xray":
            surface.alpha = min(surface.alpha, 0.3)
        elif style == "hidden_line":
            surface.color, surface.shine, surface.alpha = (1.0, 1.0, 1.0), 0.0, 1.0
        out.append(surface)
    return out


def face_is_cut(item: Item, face) -> bool:
    normal, point = item.cut
    if face.Surface.TypeId != "Part::GeomPlane" or abs(face.normalAt(0, 0).dot(normal)) < 0.9999:
        return False
    return abs((face.CenterOfGravity - point).dot(normal)) < 1e-5


def _seams(shape) -> set[int]:
    """Edges where a round face closes on itself; nobody draws those."""
    out = set()
    for face in shape.Faces:
        if face.Surface.TypeId == "Part::GeomPlane":
            continue
        for edge in face.Edges:
            if edge.isSeam(face):
                out.add(edge.hashCode())
    return out


def build(model: Model, style: str, edge_numbers: bool = False) -> Model:
    """Turn the model's shapes into triangles and lines."""
    one_of(style, "style", STYLES)
    box = app().BoundBox()
    for item in model.items:
        box.add(item.shape.BoundBox)
    deflection = max(box.DiagonalLength if model.items else 1.0, 1e-3) * 0.0008
    for item in model.items:
        if style != "wireframe":
            model.surfaces += _triangulate(item, deflection, style)
        if style == "shaded":
            continue
        seams = _seams(item.shape)
        for number, edge in enumerate(item.shape.Edges, start=item.first_edge):
            points = [] if edge.hashCode() in seams else _polyline(edge, deflection)
            if points:
                model.lines.append(raster.Line(points, number=number if edge_numbers else 0))
    return model


def cut_away(model: Model, normal, point) -> None:
    """Remove everything on the side of the plane that ``normal`` points to."""
    import Part

    box = app().BoundBox()
    for item in model.items:
        box.add(item.shape.BoundBox)
    size = box.DiagonalLength * 2 + point.distanceToPoint(box.Center) * 2 + 1
    placement = app().Placement(point, app().Rotation(app().Vector(0, 0, 1), normal))
    block = Part.makeBox(size, size, size, app().Vector(-size / 2, -size / 2, 0))
    block.Placement = placement
    away = [(s.points - tuple(point)) @ tuple(normal) for s in model.surfaces]
    model.surfaces = [s for s, d in zip(model.surfaces, away, strict=True) if d.max() < 1e-6]
    kept = []
    for item in model.items:
        shape = item.shape.cut(block)
        if shape.Faces:
            item.shape, item.cut, item.look = (
                shape,
                (normal, point),
                {"all": item.look.get("all"), "faces": {}},
            )
            kept.append(item)
    if not kept:
        raise ToolError(
            "SECTION_FAILED", "The plane leaves nothing to show.", hint="Reverse it or move its offset."
        )
    model.items = kept


# ---------------------------------------------------------------------------
# drawing
# ---------------------------------------------------------------------------


def camera_for(view, points, aspect: float, perspective: float = 0.0) -> raster.Camera:
    if isinstance(view, raster.Camera):
        return view
    if isinstance(view, (list, tuple)):
        if len(view) != 3 or not any(view):
            raise ToolError(
                "INVALID_PARAMETER", "A view direction is [x, y, z], pointing from the eye to the model."
            )
        direction, up = tuple(float(v) for v in view), (0, 0, 1)
    else:
        name = one_of(str(view), "view", VIEWS)
        direction, up = VIEWS[name]
    camera = raster.Camera(direction, up, perspective=perspective)
    camera.fit(points, aspect)
    return camera


def default_lights(camera: raster.Camera) -> list:
    """Light from over the viewer's left shoulder, whatever the view."""
    right, up, forward = camera.axes
    return [
        raster.Light("ambient", strength=0.40),
        raster.Light(direction=tuple(forward + right * 0.45 - up * 0.75), strength=0.55),
        raster.Light(direction=tuple(forward - right * 0.6 + up * 0.25), strength=0.22),
    ]


def paint(
    model: Model,
    camera,
    width: int,
    height: int,
    *,
    lights=None,
    background=PAPER,
    smooth=2,
    labels="none",
    axes=True,
):
    """One finished tile: ``(pixels, labels shown)``."""
    picture = raster.Picture(camera, width, height, smooth)
    picture.draw(model.surfaces, model.lines, lights or default_lights(camera), background)
    shown = _write_labels(model, picture, labels)
    if axes:
        raster.draw_axes(picture.pixels, camera, max(16, min(width, height) // 14))
    return picture.pixels, shown


def _write_labels(model: Model, picture, labels: str) -> int:
    import numpy as np

    spots: dict[int, tuple] = {}
    if labels == "faces":
        for number in np.unique(picture.face_at[picture.face_at > 0])[:_MAX_LABELS]:
            spots[int(number)] = picture.spot_on_face(number)
    elif labels == "edges":
        spots = dict(list(picture.edges_seen.items())[:_MAX_LABELS])
    elif labels == "components":
        for item in model.items:
            center = np.array([tuple(item.shape.BoundBox.Center)])
            x, y, _z, _w = picture.camera.screen(center, picture.width, picture.height)
            spots.setdefault(item.number, (float(x[0]), float(y[0])))
    size = 1 if min(picture.width, picture.height) < 360 or len(spots) > 60 else 2
    done = 0
    for number, spot in spots.items():
        if spot is not None:
            raster.draw_text(picture.pixels, str(number), *spot, scale=size)
            done += 1
    return done


def sheet(tiles: list):
    """Several pictures of equal size in one, two or more across."""
    import numpy as np

    if len(tiles) == 1:
        return tiles[0]
    across = math.ceil(math.sqrt(len(tiles)))
    height, width = tiles[0].shape[:2]
    rows = math.ceil(len(tiles) / across)
    out = np.ones((rows * height + (rows - 1) * 4, across * width + (across - 1) * 4, 3)) * 0.35
    for i, tile in enumerate(tiles):
        y, x = (i // across) * (height + 4), (i % across) * (width + 4)
        out[y : y + height, x : x + width] = tile
    return out
