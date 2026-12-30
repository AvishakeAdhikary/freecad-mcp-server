"""Ready-made shapes: ``primitive``, ``boolean``, ``draft_angle``, ``text``, ``gear``, ``sprocket``, ``mesh``.

They save the sketch and the extrusion where a standard shape is meant. Each compiles to one
call into :mod:`..cad.ops.shapes`. ``at`` is always a point in model coordinates.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, StrictBool, StrictInt, StrictStr, model_validator

from ..cad.ops import shapes
from .ir import FeatureNode
from .ops_weldments import _positive
from .registry import _PART, CompileState, OpSpec, _lengths
from .schema import Expr, FeatureBase, SelectorSpec
from .steps import OpCall, RefName, SelectorArg

Primitive = Literal[tuple(shapes.PRIMITIVES)]  # type: ignore[valid-type]
Boolean = Literal[tuple(shapes.BOOLEANS)]  # type: ignore[valid-type]
Align = Literal[tuple(shapes.ALIGNMENTS)]  # type: ignore[valid-type]


def _clear(model, *names: str) -> None:
    if sum(getattr(model, n) is not None for n in names) > 1:
        raise ValueError(f"give {' or '.join(names)}, not both")


class PrimitiveOp(FeatureBase):
    op: Literal["primitive"]
    type: Primitive
    #: Where it stands: a plane (default top) or a flat face.
    plane: StrictStr | None = None
    on: SelectorSpec | None = None
    #: The corner of a box or wedge, the centre of the base, or the centre of a sphere or torus.
    at: list[Expr] | None = None
    #: Turn about the plane's normal, degrees.
    rotation: Expr = 0
    #: Remove material instead of adding it. On a face, the cut goes into the part.
    cut: StrictBool = False
    #: ``false`` starts a separate body, for ``boolean``.
    merge: StrictBool = True
    #: Box and wedge: ``at`` is the centre of the base.
    centered: StrictBool = False
    length: Expr | None = None
    width: Expr | None = None
    height: Expr | None = None
    radius: Expr | None = None
    #: Instead of ``radius``.
    diameter: Expr | None = None
    top_radius: Expr | None = None
    tube_radius: Expr | None = None
    top_length: Expr | None = None
    top_width: Expr | None = None
    sides: Expr | None = None
    angle: Expr | None = None

    @model_validator(mode="before")
    @classmethod
    def _halve(cls, data):
        if isinstance(data, dict) and data.get("diameter") is not None and data.get("radius") is None:
            size = data["diameter"]
            half = f"({size}) / 2" if isinstance(size, str) else size / 2
            return {**{k: v for k, v in data.items() if k != "diameter"}, "radius": half}
        return data

    @model_validator(mode="after")
    def _needs(self):
        _clear(self, "plane", "on")
        _clear(self, "radius", "diameter")
        wanted = shapes.PRIMITIVES[self.type][1]
        names = {n.rstrip("?") for n in wanted}
        stray = [n for n in _SIZES if getattr(self, n) is not None and n not in names]
        if stray:
            raise ValueError(
                f"{', '.join(stray)} does not apply to a {self.type} (it takes {', '.join(sorted(names))})"
            )
        missing = [n for n in wanted if not n.endswith("?") and getattr(self, n) is None]
        if missing:
            raise ValueError(f"a {self.type} needs {', '.join(missing)}")
        return self


_SIZES = {
    "length": "length",
    "width": "length",
    "height": "length",
    "radius": "length",
    "top_radius": "length",
    "tube_radius": "length",
    "top_length": "length",
    "top_width": "length",
    "sides": "count",
    "angle": "angle",
}


def _site(node: FeatureNode) -> dict:
    """The placement arguments shared by everything that stands on a plane or face."""
    a = node.args
    return {
        "plane": RefName(a["plane"]) if a.get("plane") else None,
        "at": list(a["at"]) if a.get("at") else None,
        "rotation": a["rotation"],
        "unit": "mm",
    }


def _compile_primitive(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "shape": a["type"],
        **_site(node),
        "face_index": SelectorArg("on") if "on" in node.selectors else None,
        "cut": a["cut"],
        "merge": a["merge"],
        "centered": a["centered"],
        **{name: a[name] for name in _SIZES if a.get(name) is not None},
    }
    state.open_sketch = None
    return [OpCall("shapes.primitive", kwargs)], 0


class BooleanOp(FeatureBase):
    op: Literal["boolean"]
    type: Boolean
    #: The body that carries the result.
    target: SelectorSpec
    #: The bodies joined to it, subtracted from it or intersected with it.
    tools: SelectorSpec
    #: Leave the tool bodies in the part as well.
    keep_tools: StrictBool = False


def _compile_boolean(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "operation": a["type"],
        "target_index": SelectorArg("target"),
        "tool_indices": SelectorArg("tools", many=True),
        "keep_tools": a["keep_tools"],
    }
    state.open_sketch = None
    return [OpCall("shapes.boolean", kwargs)], 0


class DraftAngleOp(FeatureBase):
    op: Literal["draft_angle"]
    faces: SelectorSpec
    angle: Expr
    #: The face or plane where the faces keep their size.
    neutral: SelectorSpec | None = None
    neutral_plane: StrictStr | None = None
    reverse: StrictBool = False

    @model_validator(mode="after")
    def _needs(self):
        if (self.neutral is None) == (self.neutral_plane is None):
            raise ValueError("give exactly one of neutral (a face selector) or neutral_plane (a name)")
        return self


def _compile_draft_angle(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "face_indices": SelectorArg("faces", many=True),
        "angle": a["angle"],
        "neutral_face": SelectorArg("neutral") if "neutral" in node.selectors else None,
        "neutral_plane": RefName(a["neutral_plane"]) if a.get("neutral_plane") else None,
        "reverse": a["reverse"],
    }
    state.open_sketch = None
    return [OpCall("shapes.draft_angle", kwargs)], 0


class TextOp(FeatureBase):
    op: Literal["text"]
    text: StrictStr = Field(min_length=1)
    #: The flat face or the plane (default top) it is written on.
    on: SelectorSpec | None = None
    plane: StrictStr | None = None
    #: The middle of the text, or its lower left corner with ``align: left``. Default: the face's centre.
    at: list[Expr] | None = None
    #: Height of capital letters.
    height: Expr
    depth: Expr
    rotation: Expr = 0
    align: Align = "center"
    #: ``true`` engraves, ``false`` raises the letters.
    cut: StrictBool = True
    #: A font file or an installed font's file name (``arial``). Default: FreeCAD's drawing font.
    font: StrictStr | None = None

    @model_validator(mode="after")
    def _needs(self):
        _clear(self, "plane", "on")
        return self


def _compile_text(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "string": a["text"],
        "height": a["height"],
        "depth": a["depth"],
        **_site(node),
        "face_index": SelectorArg("on") if "on" in node.selectors else None,
        "align": a["align"],
        "cut": a["cut"],
        "font": a.get("font"),
    }
    state.open_sketch = None
    return [OpCall("shapes.text", kwargs)], 0


class GearOp(FeatureBase):
    op: Literal["gear"]
    teeth: StrictInt | StrictStr
    module: Expr
    width: Expr
    bore: Expr | None = None
    pressure_angle: Expr = 20
    #: Positive is right-handed; meshing gears need opposite signs.
    helix_angle: Expr = 0
    profile_shift: Expr = 0
    #: Teeth on the inside of a ring; ``rim`` is the material outside them (default 2.5 modules).
    internal: StrictBool = False
    rim: Expr | None = None
    plane: StrictStr | None = None
    at: list[Expr] | None = None
    rotation: Expr = 0
    merge: StrictBool = False


def _compile_gear(node: FeatureNode, state: CompileState):
    a = node.args
    names = (
        "teeth",
        "module",
        "width",
        "bore",
        "pressure_angle",
        "helix_angle",
        "profile_shift",
        "internal",
        "rim",
        "merge",
    )
    state.open_sketch = None
    return [OpCall("shapes.gear", {**{n: a.get(n) for n in names}, **_site(node)})], 0


class SprocketOp(FeatureBase):
    op: Literal["sprocket"]
    teeth: StrictInt | StrictStr
    #: ``ANSI 40``, ``ISO 606 08B``, ``Motorcycle 520``, ... or pitch and roller_diameter.
    chain: StrictStr | None = None
    pitch: Expr | None = None
    roller_diameter: Expr | None = None
    #: Default: the standard width for the chain.
    width: Expr | None = None
    bore: Expr | None = None
    plane: StrictStr | None = None
    at: list[Expr] | None = None
    rotation: Expr = 0
    merge: StrictBool = False

    @model_validator(mode="after")
    def _needs(self):
        sized = self.pitch is not None and self.roller_diameter is not None
        if (self.chain is None) == (not sized):
            raise ValueError("give chain, or both pitch and roller_diameter")
        if self.chain is None and self.width is None:
            raise ValueError("a sprocket without a standard chain needs width")
        return self


def _compile_sprocket(node: FeatureNode, state: CompileState):
    a = node.args
    names = ("teeth", "chain", "pitch", "roller_diameter", "width", "bore", "merge")
    state.open_sketch = None
    return [OpCall("shapes.sprocket", {**{n: a.get(n) for n in names}, **_site(node)})], 0


class MeshOp(FeatureBase):
    op: Literal["mesh"]
    #: STL, OBJ, PLY, 3MF, AMF or OFF. It must be closed after the repair.
    file: StrictStr
    scale: Expr = 1
    #: Moves the mesh by this much.
    at: list[Expr] | None = None
    repair: StrictBool = True


def _compile_mesh(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "file_path": a["file"],
        "scale": a["scale"],
        "at": list(a["at"]) if a.get("at") else None,
        "repair": a["repair"],
        "unit": "mm",
    }
    state.open_sketch = None
    return [OpCall("shapes.mesh", kwargs)], 0


_PRIMITIVE_VARIANTS = {
    name: ", ".join(f"{n.rstrip('?')}{' (optional)' if n.endswith('?') else ''}" for n in sizes)
    for name, (_type, sizes) in shapes.PRIMITIVES.items()
}
_TOP = {"at": _lengths(3)}


def _plane_ref(a) -> list[str]:
    return [a[n] for n in ("plane", "neutral_plane") if a.get(n)]


def _spec(name: str, model, compile, summary: str, **extra) -> OpSpec:
    return OpSpec(
        name=name, model=model, produces="feature", compile=compile, result_key="feature", summary=summary, doc_types=_PART,
        soft_refs=_plane_ref, **extra,
    )  # fmt: skip


def specs() -> dict:
    wheel = {
        "module": "length",
        "width": "length",
        "bore": "length",
        "pitch": "length",
        "roller_diameter": "length",
    }
    made = [
        _spec(
            "primitive",
            PrimitiveOp,
            _compile_primitive,
            "Box, cylinder, cone, sphere, torus, prism or wedge in one step, added or cut (cut: true).",
            fields={**_SIZES, "rotation": "angle"},
            selectors={"on": "faces"},
            normalize=_TOP,
            variants=_PRIMITIVE_VARIANTS,
        ),
        _spec(
            "boolean",
            BooleanOp,
            _compile_boolean,
            "Join, subtract or intersect separate bodies (made with merge: false).",
            selectors={"target": "bodies", "tools": "bodies"},
        ),
        _spec(
            "draft_angle",
            DraftAngleOp,
            _compile_draft_angle,
            "Taper faces for moulding, measured from a neutral face or plane.",
            fields={"angle": "angle"},
            selectors={"faces": "faces", "neutral": "faces"},
        ),
        _spec(
            "text",
            TextOp,
            _compile_text,
            "Engrave (default) or raise text on a flat face.",
            fields={"height": "length", "depth": "length", "rotation": "angle"},
            selectors={"on": "faces"},
            normalize={**_TOP, "height": _positive("length"), "depth": _positive("length")},
        ),
        _spec(
            "gear",
            GearOp,
            _compile_gear,
            "Involute gear: spur, helical or internal, with an optional bore. Reports its pitch diameter.",
            fields={
                "teeth": "count",
                "module": "length",
                "width": "length",
                "bore": "length",
                "pressure_angle": "angle",
                "helix_angle": "angle",
                "profile_shift": "scalar",
                "rim": "length",
                "rotation": "angle",
            },  # fmt: skip
            normalize=_TOP,
        ),
        _spec(
            "sprocket",
            SprocketOp,
            _compile_sprocket,
            "Roller chain sprocket for a standard chain, with an optional bore.",
            fields={
                **{k: v for k, v in wheel.items() if k != "module"},
                "teeth": "count",
                "rotation": "angle",
            },
            normalize=_TOP,
        ),
        _spec(
            "mesh",
            MeshOp,
            _compile_mesh,
            "Import a closed triangle mesh (STL, OBJ, 3MF, ...) as a solid body to cut and join.",
            fields={"scale": "scalar"},
            normalize=_TOP,
        ),
    ]
    return {spec.name: spec for spec in made}


__all__ = ["specs"]
