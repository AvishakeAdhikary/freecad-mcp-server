"""Numbers and pictures from a finished finite element analysis."""

from __future__ import annotations

import re

from . import picture, raster

#: What ``show`` can colour: array in FreeCAD's result, and the unit of the legend.
FIELDS = {
    "von_mises": ("von Mises Stress", "MPa"),
    "displacement": ("Displacement", "mm"),
    "principal": ("Major Principal Stress", "MPa"),
    "temperature": ("Temperature", "C"),
}
_KELVIN = 273.15
#: Low to high.
_COLORS = ((0.10, 0.20, 0.75), (0.10, 0.65, 0.90), (0.20, 0.75, 0.35), (0.95, 0.85, 0.15), (0.85, 0.12, 0.10))
#: Corner and mid-edge nodes of the four faces of a ten-node tetrahedron.
_TETRA_FACES = ((0, 2, 1, 6, 5, 4), (0, 1, 3, 4, 8, 7), (1, 2, 3, 5, 9, 8), (0, 3, 2, 7, 9, 6))
_TETRA10 = 24


class Block:
    """One result step: node positions, elements and the values at the nodes."""

    def __init__(self, grid):
        from vtkmodules.util.numpy_support import vtk_to_numpy

        self.points = vtk_to_numpy(grid.GetPoints().GetData()).astype(float)
        data = grid.GetPointData()
        self.values = {
            data.GetArrayName(i): vtk_to_numpy(data.GetArray(i)) for i in range(data.GetNumberOfArrays())
        }
        self._grid = grid

    def scalar(self, name: str):
        """A field as one number per node, or ``None`` when the analysis did not compute it."""
        import numpy as np

        found = self.values.get(name)
        if found is None:
            return None
        found = found.astype(float)
        if found.ndim > 1:
            found = np.linalg.norm(found, axis=1)
        return found - _KELVIN if name == "Temperature" else found

    def skin(self):
        """The outer faces of the elements, as rows of six nodes."""
        import numpy as np
        from vtkmodules.util.numpy_support import vtk_to_numpy

        types = vtk_to_numpy(self._grid.GetCellTypesArray())
        cells = self._grid.GetCells()
        offsets, nodes = vtk_to_numpy(cells.GetOffsetsArray()), vtk_to_numpy(cells.GetConnectivityArray())
        start = offsets[:-1][types == _TETRA10]
        elements = nodes[start[:, None] + np.arange(10)]
        faces = np.concatenate([elements[:, list(f)] for f in _TETRA_FACES])
        key = np.sort(faces[:, :3], axis=1)
        _unique, first, count = np.unique(key, axis=0, return_index=True, return_counts=True)
        return faces[first[count == 1]]


def blocks(pipeline) -> list[Block]:
    data = pipeline.Data
    if not hasattr(data, "GetNumberOfBlocks"):
        return [Block(data)]
    grids = [data.GetBlock(i) for i in range(data.GetNumberOfBlocks())]
    return [Block(g) for g in grids if g is not None and g.GetNumberOfPoints()]


def nodes_on(mesh, obj, names, points):
    """Rows of ``points`` that lie on the named faces.

    The result numbers its nodes in its own order, so positions connect the two.
    """
    import numpy as np

    numbers = sorted({n for name in names for n in mesh.FemMesh.getNodesByFace(obj.Shape.getElement(name))})
    if not numbers:
        return np.zeros(0, int)
    if len(points) == mesh.FemMesh.NodeCount:
        order = {n: i for i, n in enumerate(sorted(mesh.FemMesh.Nodes))}
        rows = np.array([order[n] for n in numbers])
        sample = np.array([tuple(mesh.FemMesh.getNodeById(n)) for n in numbers[:50]])
        if np.abs(points[rows[:50]] - sample).max() < 1e-3:
            return rows
    places = np.array([tuple(mesh.FemMesh.getNodeById(n)) for n in numbers])
    keys = {tuple(k): i for i, k in enumerate(np.round(points, 3))}
    return np.array([keys[k] for k in map(tuple, np.round(places, 3)) if k in keys], int)


def peak(values, points, rows=None) -> dict:
    """The largest value and where it is."""
    import numpy as np

    chosen = np.arange(len(values)) if rows is None else rows
    row = int(chosen[np.argmax(values[chosen])])
    return {"max": rounded(values[row]), "at": [rounded(v, 5) for v in points[row]]}


def rounded(value, digits: int = 5) -> float:
    return float(f"{float(value):.{digits}g}")


def far_from(points, rows, distance: float):
    """Rows of the nodes farther than ``distance`` from every node in ``rows``."""
    import numpy as np

    if not len(rows):
        return np.arange(len(points))
    cells = np.floor(points / distance).astype(int)
    near = np.zeros(len(points), bool)
    buckets: dict[tuple, list] = {}
    for row in rows:
        buckets.setdefault(tuple(cells[row]), []).append(row)
    offsets = [(i, j, k) for i in (-1, 0, 1) for j in (-1, 0, 1) for k in (-1, 0, 1)]
    unique, inverse = np.unique(cells, axis=0, return_inverse=True)
    inverse = inverse.reshape(-1)
    order = np.argsort(inverse, kind="stable")
    bounds = np.searchsorted(inverse[order], np.arange(len(unique) + 1))
    for number, cell in enumerate(unique):
        found = [
            r for o in offsets for r in buckets.get((cell[0] + o[0], cell[1] + o[1], cell[2] + o[2]), ())
        ]
        if not found:
            continue
        mine = order[bounds[number] : bounds[number + 1]]
        gap = np.linalg.norm(points[mine][:, None] - points[np.array(found)][None], axis=2).min(axis=1)
        near[mine] = gap <= distance
    return np.flatnonzero(~near)


# ---------------------------------------------------------------------------
# the solver's text output
# ---------------------------------------------------------------------------

_NUMBER = r"[-+]?\d+\.\d+E[-+]\d+"


def reactions(text: str, supports: dict[str, str]) -> dict[str, list[float]]:
    """The force of each support on the model, newtons, by the names ``supports`` gives them."""
    line = rf"total force \(fx,fy,fz\) for set (\S+)[^\n]*\n\s*({_NUMBER})\s*({_NUMBER})\s*({_NUMBER})"
    # Rigid bodies, which carry a torque, print their reference nodes the same way.
    found = {supports[m[0]]: [float(v) for v in m[1:]] for m in re.findall(line, text) if m[0] in supports}
    largest = max((abs(v) for force in found.values() for v in force), default=0.0)
    return {
        name: [rounded(v) if abs(v) > 1e-6 * largest else 0.0 for v in force] for name, force in found.items()
    }


def frequencies(text: str) -> list[float]:
    """Natural frequencies in hertz."""
    part = text.split("E I G E N V A L U E   O U T P U T", 1)
    if len(part) < 2:
        return []
    rows = re.findall(
        rf"^\s*\d+\s+{_NUMBER}\s+{_NUMBER}\s+({_NUMBER})\s+{_NUMBER}\s*$",
        part[1].split("P A R T I C I P")[0],
        re.M,
    )
    return [rounded(v) for v in rows]


def buckling_factors(text: str) -> list[float]:
    part = text.split("B U C K L I N G   F A C T O R", 1)
    if len(part) < 2:
        return []
    rows = re.findall(
        rf"^\s*\d+\s+({_NUMBER})\s*$", part[1].split("E I G E N V A L U E    N U M B E R")[0], re.M
    )
    return [rounded(v) for v in rows]


# ---------------------------------------------------------------------------
# picture
# ---------------------------------------------------------------------------


def _colors(values, low: float, high: float):
    import numpy as np

    place = np.clip((values - low) / ((high - low) or 1.0), 0, 1) * (len(_COLORS) - 1)
    steps = np.arange(len(_COLORS))
    table = np.array(_COLORS)
    return np.stack([np.interp(place, steps, table[:, c]) for c in range(3)], axis=1)


def _number(value: float) -> str:
    text = f"{value:.3g}"
    return f"{value:.0f}" if "e+" in text else f"{value:.6f}".rstrip("0") if "e" in text else text


def paint(block: Block, show: str, view, width: int, height: int, scale: float | None, modal: bool = False):
    """The deformed surface coloured by a field: ``(pixels, legend)``."""
    import numpy as np

    values = block.scalar(FIELDS[show][0])
    skin = block.skin()
    moved = block.values.get("Displacement")
    points = block.points
    factor = 0.0
    if moved is not None and len(moved):
        largest = float(np.linalg.norm(moved, axis=1).max())
        size = float(np.linalg.norm(points.max(axis=0) - points.min(axis=0)))
        factor = scale if scale is not None else (_nice(0.06 * size / largest, modal) if largest > 0 else 0.0)
        points = points + moved * factor
    triangles = np.concatenate([skin[:, list(t)] for t in ((0, 3, 5), (3, 1, 4), (5, 4, 2), (3, 4, 5))])
    used, triangles = np.unique(triangles, return_inverse=True)
    triangles = triangles.reshape(-1, 3)
    points = points[used]
    corner = points[triangles]
    flat = np.cross(corner[:, 1] - corner[:, 0], corner[:, 2] - corner[:, 0])
    low, high = float(values.min()), float(values.max())
    # Every triangle keeps its own flat normal: averaging would round off real edges.
    surface = raster.Surface(
        corner.reshape(-1, 3),
        np.arange(len(triangles) * 3).reshape(-1, 3),
        np.repeat(flat, 3, axis=0),
        shine=0.0,
        vertex_colors=_colors(values[used], low, high)[triangles].reshape(-1, 3),
    )
    model = picture.Model(surfaces=[surface])
    camera = picture.camera_for(view, points, width / height)
    pixels, _shown = picture.paint(model, camera, width, height)
    _legend_bar(pixels, low, high)
    return pixels, {
        "field": show,
        "min": rounded(low),
        "max": rounded(high),
        "unit": FIELDS[show][1],
        "deformation_scale": factor,
    }


def _nice(value: float, shrink: bool) -> float:
    """1, 2 or 5 times a power of ten, at or below ``value``. Only a mode shape may shrink."""
    if value <= 1 and not shrink:
        return 1.0
    import math

    power = 10 ** math.floor(math.log10(value))
    return float(power * next(m for m in (5, 2, 1) if m * power <= value))


def _legend_bar(pixels, low: float, high: float) -> None:
    import numpy as np

    height, width = pixels.shape[:2]
    bar, top, tall = max(8, width // 60), height // 10, height * 6 // 10
    left = width - bar - max(6, width // 80)
    pixels[top : top + tall, left : left + bar] = _colors(np.linspace(high, low, tall), low, high)[:, None]
    scale = 2 if min(width, height) >= 480 else 1
    for i in range(5):
        text = _number(high - (high - low) * i / 4)
        half = (6 * len(text) + 4) * scale / 2
        raster.draw_text(
            pixels, text, left - half - 4, top + tall * i / 4, scale=scale, color=(0.05, 0.1, 0.2), box=None
        )
