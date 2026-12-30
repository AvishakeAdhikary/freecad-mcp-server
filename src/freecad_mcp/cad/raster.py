"""A small software renderer: triangles and lines in, picture out. NumPy only.

FreeCAD can only take pictures of its 3D window, which does not exist when it runs headless,
and moving that window's camera would disturb whoever is looking at it. This draws the model
itself instead, so both modes give the same picture.
"""

from __future__ import annotations

import math
import struct
import zlib
from dataclasses import dataclass, field

#: Fragments handled at once; keeps the memory of a large picture bounded.
_CHUNK = 3_000_000
_LAYERS = 6


@dataclass
class Surface:
    """Triangles of one look. ``numbers`` says which face each triangle belongs to."""

    points: object
    triangles: object
    normals: object
    color: tuple = (0.75, 0.77, 0.8)
    alpha: float = 1.0
    shine: float = 0.25
    numbers: object = None
    texture: object = None
    uv: object = None
    vertex_colors: object = None
    casts_shadow: bool = True


@dataclass
class Line:
    points: object
    color: tuple = (0.1, 0.11, 0.13)
    width: float = 1.0
    number: int = 0
    on_top: bool = False


@dataclass
class Light:
    """``direction`` points from the light into the scene; ``position`` makes it a point light."""

    kind: str = "directional"
    color: tuple = (1.0, 1.0, 1.0)
    direction: tuple = (0.0, 0.0, -1.0)
    position: tuple | None = None
    strength: float = 1.0
    cone: float = 45.0
    shadows: bool = False


@dataclass
class Camera:
    direction: tuple
    up: tuple
    center: tuple = (0.0, 0.0, 0.0)
    height: float = 100.0
    perspective: float = 0.0  # vertical field of view in degrees; 0 = parallel projection
    distance: float = 0.0
    axes: object = field(default=None, repr=False)

    def __post_init__(self):
        import numpy as np

        forward = _unit(np.array(self.direction, float))
        up = np.array(self.up, float)
        if np.linalg.norm(np.cross(forward, up)) < 1e-6:
            up = np.array((0.0, 1.0, 0.0) if abs(forward[2]) > 0.9 else (0.0, 0.0, 1.0))
        right = _unit(np.cross(forward, up))
        self.axes = np.array([right, np.cross(right, forward), forward])
        if self.perspective and not self.distance:
            self.distance = self.height / 2 / math.tan(math.radians(self.perspective) / 2)

    def view(self, points):
        """World points -> (right, up, away from the eye)."""
        import numpy as np

        return (np.asarray(points, float) - np.asarray(self.center, float)) @ self.axes.T

    def screen(self, points, width: int, height: int):
        """World points -> pixel x, pixel y, depth (smaller is nearer) and 1/w."""
        import numpy as np

        v = self.view(points)
        scale = height / self.height
        if not self.perspective:
            return width / 2 + v[:, 0] * scale, height / 2 - v[:, 1] * scale, v[:, 2], np.ones(len(v))
        away = np.maximum(v[:, 2] + self.distance, self.distance * 1e-3)
        w = self.distance / away
        return width / 2 + v[:, 0] * scale * w, height / 2 - v[:, 1] * scale * w, -w * self.distance, w

    @property
    def eye(self):
        import numpy as np

        away = self.distance or self.height * 100
        return np.asarray(self.center, float) - self.axes[2] * away

    def fit(self, points, aspect: float, margin: float = 1.08) -> None:
        """Aim at ``points`` and make them fill the picture."""
        import numpy as np

        v = np.asarray(points, float) @ self.axes.T
        low, high = v.min(axis=0), v.max(axis=0)
        self.center = tuple(((low + high) / 2) @ self.axes)
        size = high - low
        self.height = max(size[1], size[0] / aspect, 1e-6) * margin
        if self.perspective:
            # Far enough back that the near side fits too.
            half = math.radians(self.perspective) / 2
            self.distance = self.height / 2 / math.tan(half) + size[2] / 2
            self.height = 2 * self.distance * math.tan(half)


def _unit(v):
    import numpy as np

    return v / max(float(np.linalg.norm(v)), 1e-12)


# ---------------------------------------------------------------------------
# rasterising
# ---------------------------------------------------------------------------


def _spans(tx, ty, width: int, height: int):
    """Every covered row of every triangle: ``(triangle, row, first column, columns, b1, b2)``.

    ``b1`` and ``b2`` are the barycentric coordinates along the row as ``(slope, value at 0)``.
    """
    import numpy as np

    area = (tx[:, 1] - tx[:, 0]) * (ty[:, 2] - ty[:, 0]) - (tx[:, 2] - tx[:, 0]) * (ty[:, 1] - ty[:, 0])
    y0 = np.clip(np.ceil(ty.min(axis=1) - 0.5), 0, height).astype(np.int64)
    y1 = np.clip(np.floor(ty.max(axis=1) - 0.5) + 1, 0, height).astype(np.int64)
    n = np.maximum(y1 - y0, 0)
    n[(np.abs(area) < 1e-12) | (tx.max(axis=1) < 0) | (tx.min(axis=1) > width)] = 0
    t = np.repeat(np.arange(len(n)), n)
    row = y0[t] + np.arange(len(t)) - np.repeat(np.cumsum(n) - n, n)
    ax, ay, scale = tx[t, 0], ty[t, 0], 1 / area[t]
    up = row + 0.5 - ay
    p1 = (ty[t, 2] - ay) * scale
    q1 = -ax * p1 - (tx[t, 2] - ax) * up * scale
    p2 = -(ty[t, 1] - ay) * scale
    q2 = (tx[t, 1] - ax) * up * scale - ax * p2
    low, high = np.zeros(len(t)), np.full(len(t), float(width))
    for slope, start in ((p1, q1), (p2, q2), (-p1 - p2, 1 - q1 - q2)):
        with np.errstate(divide="ignore", invalid="ignore"):
            cross = -start / slope
        low = np.where(slope > 1e-15, np.maximum(low, cross), low)
        high = np.where(slope < -1e-15, np.minimum(high, cross), high)
        high = np.where((np.abs(slope) <= 1e-15) & (start < -1e-9), -1.0, high)
    first = np.ceil(low - 0.5 - 1e-9).astype(np.int64)
    columns = np.minimum(np.floor(high - 0.5 + 1e-9).astype(np.int64) + 1, width) - first
    ok = columns > 0
    return t[ok], row[ok], first[ok], columns[ok], (p1[ok], q1[ok]), (p2[ok], q2[ok])


def _fragments(x, y, z, w, triangles, width: int, height: int):
    """Yield ``(pixel, triangle, depth, barycentric 1, barycentric 2)`` of every covered pixel."""
    import numpy as np

    t, row, first, columns, (p1, q1), (p2, q2) = _spans(x[triangles], y[triangles], width, height)
    if not len(t):
        return
    corner = triangles[t]
    z0, w0 = z[corner[:, 0]], w[corner[:, 0]]
    dz1, dz2 = z[corner[:, 1]] - z0, z[corner[:, 2]] - z0
    w1, w2 = w[corner[:, 1]], w[corner[:, 2]]
    parallel = bool((w == 1.0).all())
    ends = np.cumsum(columns)
    start = 0
    while start < len(t):
        base = ends[start - 1] if start else 0
        stop = max(start + 1, int(np.searchsorted(ends, base + _CHUNK, side="right")))
        n = columns[start:stop]
        r = np.repeat(np.arange(start, stop), n)
        px = first[r] + np.arange(len(r)) - np.repeat(np.cumsum(n) - n, n)
        cx = px + 0.5
        b1, b2 = p1[r] * cx + q1[r], p2[r] * cx + q2[r]
        depth = z0[r] + dz1[r] * b1 + dz2[r] * b2
        if not parallel:
            u, v = w1[r] * b1, w2[r] * b2
            total = w0[r] * (1 - b1 - b2) + u + v
            b1, b2 = u / total, v / total
        yield row[r] * width + px, t[r], depth, b1, b2
        start = stop


class _Batch:
    """Every surface of a scene in one set of arrays."""

    def __init__(self, surfaces: list[Surface]):
        import numpy as np

        self.surfaces = surfaces
        offsets = np.cumsum([0, *(len(s.points) for s in surfaces)])
        self.points = np.concatenate([np.asarray(s.points, float).reshape(-1, 3) for s in surfaces])
        self.normals = np.concatenate([np.asarray(s.normals, float).reshape(-1, 3) for s in surfaces])
        self.triangles = np.concatenate(
            [
                np.asarray(s.triangles, np.int64).reshape(-1, 3) + o
                for s, o in zip(surfaces, offsets, strict=False)
            ]
        )
        self.owner = np.repeat(np.arange(len(surfaces)), [len(s.triangles) for s in surfaces])
        self.color = np.array([s.color for s in surfaces], float)
        self.alpha = np.array([s.alpha for s in surfaces], float)
        self.shine = np.array([s.shine for s in surfaces], float)
        self.numbers = np.concatenate(
            [
                np.zeros(len(s.triangles), int) if s.numbers is None else np.asarray(s.numbers, int)
                for s in surfaces
            ]
        )
        self.uv = np.zeros((len(self.points), 2))
        self.vertex = np.repeat(self.color, [len(s.points) for s in surfaces], axis=0)
        for s, o in zip(surfaces, offsets, strict=False):
            if s.uv is not None:
                self.uv[o : o + len(s.points)] = s.uv
            if s.vertex_colors is not None:
                self.vertex[o : o + len(s.points)] = s.vertex_colors

    def keep(self, chosen) -> None:
        self.triangles, self.owner, self.numbers = (
            self.triangles[chosen],
            self.owner[chosen],
            self.numbers[chosen],
        )

    def at(self, values, t, b1, b2):
        c = self.triangles[t]
        return (
            values[c[:, 0]] * (1 - b1 - b2)[:, None]
            + values[c[:, 1]] * b1[:, None]
            + values[c[:, 2]] * b2[:, None]
        )


class Picture:
    """One rendered view. ``pixels`` is height x width x 3, 0 to 1."""

    def __init__(self, camera: Camera, width: int, height: int, smooth: int = 2):
        self.camera, self.width, self.height, self.smooth = camera, width, height, max(1, smooth)
        self.w, self.h = width * self.smooth, height * self.smooth
        self.pixels = None
        self.face_at = None
        self.depth = None
        self.edges_seen: dict[int, tuple[float, float]] = {}

    def draw(self, surfaces: list[Surface], lines: list[Line], lights: list[Light], background) -> Picture:
        import numpy as np

        size = self.w * self.h
        color = _background(background, self.w, self.h).reshape(-1, 3)
        self.depth = np.full(size, np.inf)
        face = np.zeros(size, int)
        surfaces = [s for s in surfaces if len(s.triangles)]
        if surfaces:
            batch = _Batch(surfaces)
            x, y, z, w = self.camera.screen(batch.points, self.w, self.h)
            if self.camera.perspective:  # drop what reaches behind the eye
                away = self.camera.view(batch.points)[:, 2] + self.camera.distance
                batch.keep((away[batch.triangles] > self.camera.distance * 0.02).all(axis=1))
            solid = (batch.alpha[batch.owner] >= 0.999) & np.array([s.texture is None for s in surfaces])[
                batch.owner
            ]
            shadows = [_ShadowMap(light, batch, solid) if light.shadows else None for light in lights]
            tri, b1, b2 = np.full(size, -1), np.zeros(size), np.zeros(size)
            # Faces of two parts in one plane: always show the same part, not a mix of both.
            step = max(float(np.ptp(z)), 1e-9) * 1e-6
            for pixel, t, d, u, v in _fragments(x, y, z, w, batch.triangles[solid], self.w, self.h):
                t = np.flatnonzero(solid)[t]
                d = np.round(d / step) * step - batch.owner[t] * step * 1e-3
                near = d < self.depth[pixel]
                pixel, t, d, u, v = pixel[near], t[near], d[near], u[near], v[near]
                order = np.argsort(-d, kind="stable")  # the nearest is written last and stays
                pixel = pixel[order]
                self.depth[pixel], tri[pixel], b1[pixel], b2[pixel] = d[order], t[order], u[order], v[order]
            seen = np.flatnonzero(tri >= 0)
            if len(seen):
                color[seen] = self._shade(batch, tri[seen], b1[seen], b2[seen], lights, shadows)[0]
                face[seen] = batch.numbers[tri[seen]]
            self._blend(batch, np.flatnonzero(~solid), (x, y, z, w), color, face, lights, shadows)
        for line in lines:
            self._line(line, color)
        self.face_at = face.reshape(self.h, self.w)
        self.pixels = _shrink(color.reshape(self.h, self.w, 3), self.smooth)
        return self

    def _shade(self, batch, t, b1, b2, lights, shadows):
        import numpy as np

        owner = batch.owner[t]
        base, alpha = batch.at(batch.vertex, t, b1, b2), batch.alpha[owner].copy()
        for number in np.unique(owner):
            texture = batch.surfaces[number].texture
            if texture is not None:
                mine = owner == number
                uv = batch.at(batch.uv, t[mine], b1[mine], b2[mine])
                rows = np.clip((uv[:, 1] * texture.shape[0]).astype(int), 0, texture.shape[0] - 1)
                columns = np.clip((uv[:, 0] * texture.shape[1]).astype(int), 0, texture.shape[1] - 1)
                texel = texture[rows, columns]
                base[mine], alpha[mine] = texel[:, :3], alpha[mine] * texel[:, 3]
        normal = batch.at(batch.normals, t, b1, b2)
        normal /= np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-12)
        place = batch.at(batch.points, t, b1, b2)
        towards = (
            self.camera.eye - place
            if self.camera.perspective
            else np.broadcast_to(-self.camera.axes[2], place.shape)
        )
        towards = towards / np.maximum(np.linalg.norm(towards, axis=1, keepdims=True), 1e-12)
        away = (normal * towards).sum(axis=1) < 0  # the inside of an open surface
        normal[away] *= -1
        out = np.zeros_like(base)
        gloss = np.zeros((len(base), 1))
        for light, shadow in zip(lights, shadows, strict=True):
            tint = np.array(light.color, float) * light.strength
            if light.kind == "ambient":
                out += base * tint
                continue
            ray, fade = _ray(light, place)
            facing = np.maximum(-(normal * ray).sum(axis=1), 0) * fade
            half = towards - ray
            half /= np.maximum(np.linalg.norm(half, axis=1, keepdims=True), 1e-12)
            spark = np.maximum((normal * half).sum(axis=1), 0) ** 40 * (facing > 0) * fade
            if shadow is not None:
                lit = shadow.lit(place, normal)
                facing, spark = facing * lit, spark * lit
            out += base * tint * facing[:, None]
            gloss += (spark * batch.shine[owner])[:, None] * light.strength
        return np.clip(out + gloss, 0, 1), alpha

    def _blend(self, batch, chosen, screen, color, face, lights, shadows) -> None:
        """Transparent surfaces and images, farthest layer first."""
        import numpy as np

        if not len(chosen):
            return
        found = []
        for pixel, t, d, u, v in _fragments(*screen, batch.triangles[chosen], self.w, self.h):
            near = d <= self.depth[pixel] + 1e-9
            found.append((pixel[near], chosen[t[near]], d[near], u[near], v[near]))
        pixel, t, d, u, v = (
            (np.concatenate(c) for c in zip(*found, strict=True)) if found else [np.zeros(0)] * 5
        )
        if not len(pixel):
            return
        order = np.lexsort((d, pixel))
        pixel, t, d, u, v = pixel[order], t[order], d[order], u[order], v[order]
        first = np.r_[True, pixel[1:] != pixel[:-1]]
        starts = np.flatnonzero(first)
        layer = np.arange(len(pixel)) - np.repeat(starts, np.diff(np.r_[starts, len(pixel)]))
        for number in range(min(_LAYERS, int(layer.max()) + 1) - 1, -1, -1):
            mine = layer == number
            shade, alpha = self._shade(batch, t[mine], u[mine], v[mine], lights, shadows)
            p = pixel[mine]
            color[p] = color[p] * (1 - alpha[:, None]) + shade * alpha[:, None]
            if number == 0:
                face[p] = np.where(face[p] == 0, batch.numbers[t[mine]], face[p])

    def _line(self, line: Line, color) -> None:
        import numpy as np

        points = np.asarray(line.points, float).reshape(-1, 3)
        if len(points) < 2:
            return
        x, y, z, _w = self.camera.screen(points, self.w, self.h)
        steps = np.maximum(np.abs(np.diff(x)), np.abs(np.diff(y)))
        n = np.minimum(np.ceil(steps).astype(int) + 1, 4 * (self.w + self.h))
        s = np.repeat(np.arange(len(n)), n)
        along = (np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)) / np.repeat(
            np.maximum(n - 1, 1), n
        )
        px = np.floor(x[s] + (x[s + 1] - x[s]) * along).astype(int)
        py = np.floor(y[s] + (y[s + 1] - y[s]) * along).astype(int)
        pz = z[s] + (z[s + 1] - z[s]) * along
        ok = (px >= 0) & (px < self.w) & (py >= 0) & (py < self.h)
        px, py, pz = px[ok], py[ok], pz[ok]
        if not line.on_top and len(px):
            # Behind the surface in every pixel around it: hidden.
            behind = np.full(len(px), -np.inf)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    at = np.clip(py + dy, 0, self.h - 1) * self.w + np.clip(px + dx, 0, self.w - 1)
                    behind = np.maximum(behind, self.depth[at])
            slack = 1e-3 * (self.camera.height if not self.camera.perspective else self.camera.distance)
            ok = pz <= behind + slack
            px, py = px[ok], py[ok]
        if not len(px):
            return
        if line.number and len(px) > 6 * self.smooth:
            middle = len(px) // 2
            self.edges_seen[line.number] = (px[middle] / self.smooth, py[middle] / self.smooth)
        reach = max(1, round(line.width * self.smooth))
        for dx in range(reach):
            for dy in range(reach):
                qx, qy = px + dx - reach // 2, py + dy - reach // 2
                ok = (qx >= 0) & (qx < self.w) & (qy >= 0) & (qy < self.h)
                color[qy[ok] * self.w + qx[ok]] = line.color

    def spot_on_face(self, number: int) -> tuple[float, float] | None:
        """A pixel well inside the visible part of a face, for its label."""
        import numpy as np

        ys, xs = np.nonzero(self.face_at == number)
        if len(xs) < 12 * self.smooth**2:
            return None
        best = np.argmin((xs - xs.mean()) ** 2 + (ys - ys.mean()) ** 2)
        return xs[best] / self.smooth, ys[best] / self.smooth


def _ray(light: Light, place):
    import numpy as np

    if light.position is None:
        return np.broadcast_to(_unit(np.array(light.direction, float)), place.shape), np.ones(len(place))
    ray = place - np.array(light.position, float)
    ray = ray / np.maximum(np.linalg.norm(ray, axis=1, keepdims=True), 1e-12)
    if light.kind != "spot":
        return ray, np.ones(len(place))
    edge = math.cos(math.radians(light.cone) / 2)
    inside = (ray * _unit(np.array(light.direction, float))).sum(axis=1)
    return ray, np.clip((inside - edge) / max(1e-6, (1 - edge) * 0.2), 0, 1)


class _ShadowMap:
    SIZE = 1400

    def __init__(self, light: Light, batch: _Batch, solid):
        import numpy as np

        casters = solid & np.array([s.casts_shadow for s in batch.surfaces])[batch.owner]
        points = batch.points[batch.triangles[casters].ravel()] if casters.any() else batch.points
        direction = light.direction
        if light.position is not None:
            direction = tuple(points.mean(axis=0) - np.array(light.position))
        self.camera = Camera(direction, (0, 0, 1))
        self.camera.fit(points, 1.0)
        x, y, z, w = self.camera.screen(batch.points, self.SIZE, self.SIZE)
        self.depth = np.full(self.SIZE * self.SIZE, np.inf)
        for pixel, _t, d, _u, _v in _fragments(x, y, z, w, batch.triangles[casters], self.SIZE, self.SIZE):
            np.minimum.at(self.depth, pixel, d)
        self.slack = self.camera.height / self.SIZE * 2.5

    def lit(self, place, normal):
        import numpy as np

        x, y, z, _w = self.camera.screen(place + normal * self.slack, self.SIZE, self.SIZE)
        inside = (x > 2) & (x < self.SIZE - 3) & (y > 2) & (y < self.SIZE - 3)
        px, py, z = x[inside].astype(int), y[inside].astype(int), z[inside]
        found = np.zeros(len(px))
        for dx in (-2, 0, 2):
            for dy in (-2, 0, 2):
                found += z <= self.depth[(py + dy) * self.SIZE + px + dx] + self.slack
        out = np.ones(len(place))
        out[inside] = 0.35 + 0.65 * found / 9
        return out


def _background(value, width: int, height: int):
    """One colour, ``(top, bottom)`` colours, or an image to stretch over the picture."""
    import numpy as np

    if hasattr(value, "shape"):
        rows = np.arange(height) * value.shape[0] // height
        columns = np.arange(width) * value.shape[1] // width
        return value[rows][:, columns, :3].astype(float).copy()
    if isinstance(value[0], (int, float)):
        value = (value, value)
    along = np.linspace(0, 1, height)[:, None, None]
    top, bottom = np.array(value[0], float), np.array(value[1], float)
    return np.broadcast_to(top * (1 - along) + bottom * along, (height, width, 3)).copy()


def _shrink(pixels, factor: int):
    if factor == 1:
        return pixels
    h, w = pixels.shape[0] // factor, pixels.shape[1] // factor
    return pixels.reshape(h, factor, w, factor, 3).mean(axis=(1, 3))


# ---------------------------------------------------------------------------
# labels and files
# ---------------------------------------------------------------------------

_GLYPHS = {
    "0": "0E11131519110E", "1": "040C040404040E", "2": "0E11010204081F", "3": "1F02040201110E",
    "4": "02060A121F0202", "5": "1F101E0101110E", "6": "0608101E11110E", "7": "1F010204080808",
    "8": "0E11110E11110E", "9": "0E11110F01020C", "X": "11110A040A1111", "Y": "11110A04040404",
    "Z": "1F01020408101F", "-": "0000001F000000", ".": "00000000000C0C",
}  # fmt: skip


def _text_mask(text: str, scale: int):
    import numpy as np

    rows = np.zeros((7, 6 * len(text) - 1), bool)
    for i, letter in enumerate(text):
        code = bytes.fromhex(_GLYPHS[letter])
        for r in range(7):
            for c in range(5):
                rows[r, i * 6 + c] = code[r] >> (4 - c) & 1
    return rows.repeat(scale, axis=0).repeat(scale, axis=1)


def draw_text(
    pixels, text: str, x: float, y: float, *, scale: int = 2, color=(1, 1, 1), box=(0.05, 0.2, 0.45)
) -> None:
    """Digits and axis letters centred on ``x, y``, on a filled box unless ``box`` is ``None``."""
    mask = _text_mask(text, scale)
    pad = 2 * scale if box is not None else 0
    h, w = mask.shape[0] + 2 * pad, mask.shape[1] + 2 * pad
    if h > pixels.shape[0] or w > pixels.shape[1]:
        return
    left = int(min(max(x - w / 2, 0), pixels.shape[1] - w))
    top = int(min(max(y - h / 2, 0), pixels.shape[0] - h))
    area = pixels[top : top + h, left : left + w]
    if box is not None:
        area[:] = box
    area[pad : h - pad, pad : w - pad][mask] = color


def draw_axes(pixels, camera: Camera, size: int = 34) -> None:
    """The X, Y and Z directions in the lower left corner."""
    import numpy as np

    height = pixels.shape[0]
    centre = (size + 14, height - size - 14)
    order = sorted(range(3), key=lambda i: -camera.axes[2][i])
    for i in order:
        color = ((0.85, 0.15, 0.15), (0.1, 0.6, 0.15), (0.15, 0.3, 0.9))[i]
        dx, dy = camera.axes[0][i] * size, -camera.axes[1][i] * size
        for along in np.linspace(0, 1, size * 2):
            x, y = int(centre[0] + dx * along), int(centre[1] + dy * along)
            pixels[y - 1 : y + 1, x - 1 : x + 1] = color
        if math.hypot(dx, dy) > 6:
            draw_text(
                pixels, "XYZ"[i], centre[0] + dx * 1.25, centre[1] + dy * 1.25, scale=1, color=color, box=None
            )


def png(pixels, dpi: float = 96.0) -> bytes:
    import numpy as np

    data = np.clip(np.asarray(pixels) * 255 + 0.5, 0, 255).astype(np.uint8)
    height, width = data.shape[:2]
    rows = np.zeros((height, 1 + width * 3), np.uint8)
    # "Up" filter: neighbouring rows are alike, so the file shrinks to about half.
    flat = data.reshape(height, -1)
    rows[:, 0] = 2
    rows[:, 1:] = flat - np.vstack([np.zeros((1, width * 3), np.uint8), flat[:-1]])

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    per_metre = round(dpi / 0.0254)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"pHYs", struct.pack(">IIB", per_metre, per_metre, 1))
        + chunk(b"IDAT", zlib.compress(rows.tobytes(), 9))
        + chunk(b"IEND", b"")
    )
