"""What a tool path does: its moves, time and limits, and the material it leaves or should not touch.

The check removes material from a height map of the stock, seen along the spindle, and compares
what is left with the model. That finds cuts into the part, moves at rapid speed through
material, and what was left standing. It sees one height per place, so undercuts stay invisible.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import picture, raster

RAPID = 3000.0  # mm/min, for the time estimate only
_ARC_STEP = math.radians(6)
_CELLS = 360  # along the longer side of the stock
_CUTS = {"G1", "G01", "G2", "G02", "G3", "G03"}
_RAPIDS = {"G0", "G00"}
_CYCLES = {"G73", "G81", "G82", "G83", "G74", "G84"}


@dataclass
class Moves:
    """A path as straight pieces. ``cut`` tells feed moves from rapid ones."""

    start: list = field(default_factory=list)
    end: list = field(default_factory=list)
    cut: list = field(default_factory=list)
    feed: list = field(default_factory=list)

    def add(self, a, b, cut: bool, feed: float) -> None:
        if a != b:
            self.start.append(a)
            self.end.append(b)
            self.cut.append(cut)
            self.feed.append(feed)


def moves(commands, spec) -> Moves:
    """Straight pieces of a path, arcs and drilling cycles included."""
    out = Moves()
    at: tuple = (None, None, None)
    for command in commands:
        name, p = command.Name.upper(), command.Parameters
        if name not in _CUTS and name not in _RAPIDS and name not in _CYCLES:
            continue
        to = tuple(p.get(axis, at[i]) for i, axis in enumerate("XYZ"))
        if name in _CYCLES:
            to = (to[0], to[1], at[2])
            _cycle(out, at, to, p, spec)
            at = (to[0], to[1], p.get("R", at[2]))
            continue
        if None in to:  # the first moves only set one axis at a time
            at = to
            continue
        if None in at:
            at = tuple(t if a is None else a for a, t in zip(at, to, strict=True))
        if name in _RAPIDS:
            out.add(at, to, False, RAPID)
        else:
            vertical = to[2] < at[2] and math.dist(at[:2], to[:2]) < 1e-6
            feed = p.get("F", 0.0) * 60 or (spec.plunge if vertical else spec.feed)
            points = [to] if name in ("G1", "G01") else _arc(at, to, p, name in ("G2", "G02"))
            for point in points:
                out.add(at, point, True, feed)
                at = point
        at = to
    return out


def _cycle(out: Moves, at, to, p, spec) -> None:
    """A drilling cycle: down at feed, back up at rapid."""
    if None in to or "Z" not in p:
        return
    retract = p.get("R", to[2])
    top = (to[0], to[1], to[2])
    if None not in at:
        out.add(at, top, False, RAPID)
    bottom = (to[0], to[1], p["Z"])
    approach = (to[0], to[1], retract)
    out.add(top, approach, False, RAPID)
    out.add(approach, bottom, True, p.get("F", 0.0) * 60 or spec.plunge)
    out.add(bottom, approach, False, RAPID)


def _arc(a, b, p, clockwise: bool) -> list:
    cx, cy = a[0] + p.get("I", 0.0), a[1] + p.get("J", 0.0)
    radius = math.hypot(a[0] - cx, a[1] - cy)
    if radius < 1e-9:
        return [b]
    first, last = math.atan2(a[1] - cy, a[0] - cx), math.atan2(b[1] - cy, b[0] - cx)
    sweep = (first - last if clockwise else last - first) % (2 * math.pi)
    if sweep < 1e-6:
        sweep = 2 * math.pi
    count = max(1, math.ceil(sweep / _ARC_STEP))
    sign = -1 if clockwise else 1
    points = []
    for i in range(1, count):
        angle = first + sign * sweep * i / count
        points.append(
            (cx + radius * math.cos(angle), cy + radius * math.sin(angle), a[2] + (b[2] - a[2]) * i / count)
        )
    return [*points, b]


def summary(found: Moves) -> dict:
    import numpy as np

    start, end, cut = np.array(found.start), np.array(found.end), np.array(found.cut)
    length = np.linalg.norm(end - start, axis=1)
    minutes = float((length / np.maximum(np.array(found.feed), 1e-6)).sum())
    return {
        "lowest_z": round(float(end[cut][:, 2].min()), 4),
        "cut_length_mm": round(float(length[cut].sum()), 1),
        "minutes": round(minutes, 2),
    }


class Workpiece:
    """The stock as a grid of heights, and the model's heights on the same grid."""

    def __init__(self, stock, model_shapes):
        import numpy as np

        box = stock.BoundBox
        self.cell = max(box.XLength, box.YLength) / _CELLS
        self.x0, self.y0 = box.XMin, box.YMin
        self.columns, self.rows = (
            max(1, round(box.XLength / self.cell)),
            max(1, round(box.YLength / self.cell)),
        )
        self.bottom, self.top = box.ZMin, box.ZMax
        self.height = self._heights([stock])
        self.outside = ~np.isfinite(self.height)
        self.height[self.outside] = self.bottom
        target = self._heights(model_shapes)
        self.empty = ~np.isfinite(target)
        target[self.empty] = self.bottom
        self.target = target
        #: The lowest height each place may be cut to. Two cells of slack at the walls: the round
        #: tool and the round hole are both only approximated by cells.
        self.allowed = _lowest(_lowest(target))
        #: Depth of the deepest rapid move through material.
        self.crash = 0.0

    def _heights(self, shapes):
        """The highest surface over every grid cell, as the spindle sees it."""
        import numpy as np

        surfaces = []
        for shape in shapes:
            points, triangles = shape.tessellate(min(0.05, self.cell / 4))
            surfaces.append(
                (
                    np.array([tuple(p) for p in points], float).reshape(-1, 3),
                    np.array(triangles, int).reshape(-1, 3),
                )
            )
        out = np.full((self.rows, self.columns), -np.inf)
        flat = out.reshape(-1)
        for points, triangles in surfaces:
            x, y = (points[:, 0] - self.x0) / self.cell, (points[:, 1] - self.y0) / self.cell
            ones = np.ones(len(points))
            for pixel, _t, depth, _u, _v in raster._fragments(
                x, y, -points[:, 2], ones, triangles, self.columns, self.rows
            ):
                np.maximum.at(flat, pixel, -depth)
        return out

    def remove(self, found: Moves, spec, into_part: bool = False) -> tuple[float, float]:
        """Cut along the moves; returns the removed volume and how far the part was cut into.

        ``into_part`` says that is the purpose, as for threads, chamfers and engraving.
        """
        import numpy as np

        before = self.height.copy()
        reach = spec.diameter / 2 / self.cell
        span = np.arange(-math.ceil(reach), math.ceil(reach) + 1)
        dx, dy = (g.ravel() for g in np.meshgrid(span, span))
        radius = np.hypot(dx, dy) * self.cell
        inside = radius <= spec.diameter / 2
        dx, dy, lift = dx[inside], dy[inside], spec.profile(radius[inside])
        start, end, cut = np.array(found.start), np.array(found.end), np.array(found.cut)
        for rapid in (False, True):  # cuts first: a rapid move back through a cut slot is fine
            mine = ~cut if rapid else cut
            for x, y, z in self._samples(start[mine], end[mine]):
                column, row = (x[:, None] + dx).ravel(), (y[:, None] + dy).ravel()
                level = (z[:, None] + lift).ravel()
                good = (column >= 0) & (column < self.columns) & (row >= 0) & (row < self.rows)
                place = row[good] * self.columns + column[good]
                if rapid:
                    self.crash = max(
                        self.crash, float((self.height.reshape(-1)[place] - level[good]).max(initial=0.0))
                    )
                else:
                    np.minimum.at(self.height.reshape(-1), place, level[good])
        self.height = np.maximum(self.height, self.bottom)
        taken = before - self.height
        volume = float(taken[~self.outside].sum()) * self.cell**2
        if into_part:
            cut = taken > 0
            self.target[cut] = np.minimum(self.target[cut], self.height[cut])
            self.allowed = np.minimum(self.allowed, _lowest(_lowest(self.target)))
            return volume, 0.0
        gouge = np.where(taken > 0, self.allowed - self.height, 0.0)[~self.outside]
        return volume, _short(float(gouge.max())) if (gouge > 0.05).sum() > 3 else 0.0

    def _samples(self, start, end, batch: int = 4000):
        """Grid positions along the moves, closer together than one cell."""
        import numpy as np

        if not len(start):
            return
        count = (
            np.maximum(1, np.ceil(np.linalg.norm((end - start)[:, :2], axis=1) / self.cell)).astype(int) + 1
        )
        owner = np.repeat(np.arange(len(start)), count)
        first = np.cumsum(count) - count
        share = (np.arange(len(owner)) - first[owner]) / np.maximum(count[owner] - 1, 1)
        points = start[owner] + (end - start)[owner] * share[:, None]
        x = np.floor((points[:, 0] - self.x0) / self.cell).astype(int)
        y = np.floor((points[:, 1] - self.y0) / self.cell).astype(int)
        for i in range(0, len(points), batch):
            yield x[i : i + batch], y[i : i + batch], points[i : i + batch, 2]

    def compare(self) -> dict:
        """The finished piece against the model. What is left standing, with one cell of slack at the walls."""
        rest = (self.height - _highest(self.target))[~self.outside]
        out = {"left_mm3": _short(float(rest[rest > 0.02].sum()) * self.cell**2)}
        if self.crash > 0.05:
            out["rapid_through_material_mm"] = _short(self.crash)
        return out

    def surface(self):
        """The machined piece as triangles: grey as the model, blue where material is left, red where cut away."""
        import numpy as np

        base = np.empty((*self.height.shape, 3))
        base[:] = (0.74, 0.76, 0.80)
        base[(self.height - _highest(self.target)) > 0.05] = (0.45, 0.62, 0.92)
        base[(self.allowed - self.height) > 0.05] = (0.90, 0.20, 0.15)
        x = self.x0 + (np.arange(self.columns) + 0.5) * self.cell
        y = self.y0 + (np.arange(self.rows) + 0.5) * self.cell
        gx, gy = np.meshgrid(x, y)
        points = np.stack([gx, gy, self.height], axis=2).reshape(-1, 3)
        number = np.arange(self.rows * self.columns).reshape(self.rows, self.columns)
        a, b, c, d = (
            number[:-1, :-1].ravel(),
            number[:-1, 1:].ravel(),
            number[1:, 1:].ravel(),
            number[1:, :-1].ravel(),
        )
        gone = (self.height <= self.bottom + 1e-6).ravel()
        solid = ~(gone[a] & gone[b] & gone[c] & gone[d])
        triangles = np.concatenate([np.stack([a, b, c], 1)[solid], np.stack([a, c, d], 1)[solid]])
        corner = points[triangles]
        flat = np.repeat(np.cross(corner[:, 1] - corner[:, 0], corner[:, 2] - corner[:, 0]), 3, axis=0)
        return raster.Surface(
            corner.reshape(-1, 3), np.arange(len(triangles) * 3).reshape(-1, 3), flat,
            shine=0.0, vertex_colors=base.reshape(-1, 3)[triangles].reshape(-1, 3),
        )  # fmt: skip


def _lowest(heights):
    """The lowest value within one cell of each place, which hides steps that fall between cells."""
    return -_highest(-heights)


def _highest(heights):
    import numpy as np

    padded = np.pad(heights, 1, mode="edge")
    rows, columns = heights.shape
    return np.maximum.reduce([padded[i : i + rows, j : j + columns] for i in range(3) for j in range(3)])


def _short(value: float) -> float:
    return float(f"{value:.4g}")


# ---------------------------------------------------------------------------
# pictures
# ---------------------------------------------------------------------------

_PATH_COLORS = (
    (0.05, 0.45, 0.80), (0.10, 0.55, 0.20), (0.75, 0.35, 0.05), (0.55, 0.15, 0.60), (0.70, 0.10, 0.20), (0.05, 0.55, 0.55),
)  # fmt: skip


def path_picture(shapes, paths: list[Moves], view, width: int, height: int):
    """The model with its tool paths: one colour per operation, rapid moves in grey."""
    model = picture.Model([picture.Item(s, {"all": None, "faces": {}}) for s in shapes])
    picture.build(model, "shaded_edges")
    for surface in model.surfaces:
        surface.alpha = 0.55
    for number, found in enumerate(paths):
        color = _PATH_COLORS[number % len(_PATH_COLORS)]
        for points, cut in _chains(found):
            model.lines.append(
                raster.Line(points, color if cut else (0.62, 0.62, 0.62), 1.6 if cut else 0.8, on_top=False)
            )
    return _paint(model, view, width, height)


def result_picture(piece: Workpiece, view, width: int, height: int):
    return _paint(picture.Model(surfaces=[piece.surface()]), view, width, height)


def _paint(model, view, width: int, height: int):
    camera = picture.camera_for(view, model.points(), width / height)
    return picture.paint(model, camera, width, height)[0]


def _chains(found: Moves):
    """Consecutive moves of one kind as polylines."""
    import numpy as np

    chain, kind = [], None
    for a, b, cut in zip(found.start, found.end, found.cut, strict=True):
        if chain and cut == kind and chain[-1] == a:
            chain.append(b)
            continue
        if chain:
            yield np.array(chain), kind
        chain, kind = [a, b], cut
    if chain:
        yield np.array(chain), kind
