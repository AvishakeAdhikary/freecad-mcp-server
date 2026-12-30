"""``fem``: analyse the part the plan builds. ``cam``: machine it.

Both name faces with selectors, also inside their lists, and both bring results back: the
numbers appear under ``results`` in the answer of ``execute_cad_plan``.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import StrictInt, StrictStr, model_validator

from ..cad import cam_tools, fem_result
from ..cad.ops import cam, fem
from .errors import DslError, join_path
from .ir import FeatureNode
from .nested import WithSelectors, selector
from .registry import _PART, CompileState, OpSpec
from .schema import Expr, FeatureBase, SelectorSpec
from .steps import OpCall, RefName, SelectorArg

Analysis = Literal[tuple(fem.ANALYSES)]  # type: ignore[valid-type]
Show = Literal[tuple(fem_result.FIELDS)]  # type: ignore[valid-type]


def _bad(message: str, path: str, hint: str = "") -> DslError:
    return DslError("DSL_SCHEMA_INVALID", message, path=path, hint=hint)


# ---------------------------------------------------------------------------
# lists whose items carry their own faces
# ---------------------------------------------------------------------------


_KIND_NAMES = {"text": "a text", "bool": "true or false", "int": "a whole number"}


def _with_faces(name: str, fields_of, nouns: tuple[str, ...] = ("faces",)):
    """Normalize ``[{faces: <selector>, ...}]``. ``fields_of(item, path)`` gives the other fields' kinds."""

    def normalize(raw, convert, path):
        if not isinstance(raw, list) or not raw:
            raise _bad(f"{name} is a list of mappings.", path)
        values, selectors = [], {}
        for index, item in enumerate(raw):
            where = join_path(path, index)
            if not isinstance(item, dict):
                raise _bad(f"An item of {name} is a mapping.", where)
            kinds, needs_faces = fields_of(item, where)
            unknown = sorted(set(item) - set(kinds) - {"type", *nouns})
            if unknown:
                raise _bad(
                    f"Unknown field(s): {', '.join(unknown)}.",
                    where,
                    f"Fields: {', '.join((*nouns, *kinds))}.",
                )
            value = {"type": item["type"]} if "type" in item else {}
            chosen = [noun for noun in nouns if item.get(noun) is not None]
            for noun in chosen:
                key = f"{name}.{index}.{noun}"
                selectors[key] = selector(noun, item[noun], convert, join_path(where, noun))
                value[noun] = key
            if needs_faces and not chosen:
                raise _bad("faces is required.", where, "faces: {of: Base, select: top}")
            for field, kind in kinds.items():
                if item.get(field) is not None:
                    value[field] = _field(item[field], kind, convert, join_path(where, field))
            values.append(value)
        return WithSelectors(values, selectors)

    return normalize


def _field(raw, kind: str, convert, path: str):
    if kind in ("text", "bool", "int"):
        if kind == "text" and isinstance(raw, int) and not isinstance(raw, bool):  # tool: 2
            return str(raw)
        wanted = {"text": str, "bool": bool, "int": int}[kind]
        if not isinstance(raw, wanted) or (kind == "int" and isinstance(raw, bool)):
            raise _bad(f"Expected {_KIND_NAMES[kind]}, not {raw!r}.", path)
        return raw
    if kind in ("direction", "point"):
        if kind == "direction" and isinstance(raw, str):
            return raw
        if not isinstance(raw, list) or len(raw) != 3:
            raise _bad("Expected [x, y, z].", path)
        unit = "length" if kind == "point" else "scalar"
        return [convert(v, unit, join_path(path, i)) for i, v in enumerate(raw)]
    return convert(raw, kind, path)


def _filled(items) -> list[dict]:
    """The list as the operation takes it: selector keys become placeholders."""
    return [
        {
            k: SelectorArg(v, many=True)
            if k in ("faces", "edges")
            else list(v)
            if isinstance(v, (list, tuple))
            else v
            for k, v in item.items()
        }
        for item in items or ()
    ]


# ---------------------------------------------------------------------------
# fem
# ---------------------------------------------------------------------------


class FemOp(FeatureBase):
    op: Literal["fem"]
    analysis: Analysis = "static"
    #: Faces that cannot move.
    fixed: SelectorSpec | None = None
    #: ``{type, faces, ...}``: see the variants.
    loads: list[dict[str, Any]] | None = None
    #: Default: the part's own material. A name, or numbers in MPa and kg/m3.
    material: StrictStr | dict[StrictStr, float] | None = None
    #: Element size. Default: from the part's size and wall thickness.
    mesh_size: Expr | None = None
    #: ``{faces, size}``: smaller elements where the detail matters.
    refine: list[dict[str, Any]] | None = None
    #: How many frequencies or buckling factors.
    modes: StrictInt = 6
    #: Faces whose own displacement and stress are wanted.
    report: SelectorSpec | None = None
    #: What the picture at ``path`` shows.
    show: Show | None = None
    path: StrictStr | None = None

    @model_validator(mode="after")
    def _needs(self):
        if self.show and not self.path:
            raise ValueError(
                "show needs path, the picture file to write; fem_analysis returns a picture directly"
            )
        return self


_LOAD_KINDS = {
    "number": "scalar", "length": "length", "vector": "direction",
}  # fmt: skip


def _load_fields(item: dict, path: str) -> tuple[dict, bool]:
    kind = item.get("type")
    if kind not in fem.LOADS:
        raise _bad(f"Unknown load type {kind!r}.", join_path(path, "type"), f"Types: {', '.join(fem.LOADS)}.")
    fields = {k: "point" if k == "point" else _LOAD_KINDS[v] for k, v in fem.LOADS[kind].items()}
    return fields, kind not in fem._EVERYWHERE


def _compile_fem(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "analysis": a["analysis"],
        "name": node.id,
        "fixed": SelectorArg("fixed", many=True) if "fixed" in node.selectors else None,
        "loads": _filled(a.get("loads")),
        "material": dict(a["material"]) if isinstance(a.get("material"), dict) else a.get("material"),
        "mesh_size": a.get("mesh_size"),
        "refine": _filled(a.get("refine")),
        "modes": a["modes"],
        "report_faces": SelectorArg("report", many=True) if "report" in node.selectors else None,
        "show": a.get("show"),
        "output_path": a.get("path"),
    }
    state.open_sketch = None
    return [OpCall("fem.fem_analysis", kwargs)], 0


def _describe_load(name: str) -> str:
    fields = ", ".join(fem.LOADS[name])
    return f"{'' if name in fem._EVERYWHERE else 'faces, '}{fields}{fem.LOAD_UNITS[name]}"


# ---------------------------------------------------------------------------
# cam
# ---------------------------------------------------------------------------


class CamOp(FeatureBase):
    op: Literal["cam"]
    #: ``{type, faces | edges | sketch, tool, ...}``: see the variants.
    operations: list[dict[str, Any]]
    #: ``{type, diameter, ...}``. Speeds and feeds are estimated from ``material`` when left out.
    tools: list[dict[str, Any]]
    #: ``{margin, top, bottom}``, ``{length, width, height}`` or ``{diameter, height}``. Default: the part's box.
    stock: dict[StrictStr, Any] | None = None
    material: Literal[tuple(cam_tools.MATERIALS)] | None = None  # type: ignore[valid-type]
    #: The side of the part that faces the spindle.
    side: Literal[tuple(cam.SIDES)] = "top"  # type: ignore[valid-type]
    #: Where the program's zero is.
    origin: Literal[tuple(cam.ORIGINS)] = "model"  # type: ignore[valid-type]
    post: StrictStr = "grbl"
    #: The G-code file to write.
    path: StrictStr | None = None
    inches: bool = False
    #: Fastest spindle speed of the machine (rpm).
    max_speed: float = 24000
    show: Literal[cam.SHOWS] | None = None  # type: ignore[valid-type]
    #: The picture file for ``show``.
    picture: StrictStr | None = None

    @model_validator(mode="after")
    def _needs(self):
        if self.show and not self.picture:
            raise ValueError(
                "show needs picture, the image file to write; cam_job returns a picture directly"
            )
        return self


#: How the kinds of :mod:`..cad.options` are read from a plan.
_PLAN_KINDS = {"number": "scalar"}


def _plan_fields(fields: dict) -> dict:
    return {k: _PLAN_KINDS.get(v, v) for k, v in fields.items()}


def _operation_fields(item: dict, path: str) -> tuple[dict, bool]:
    kind = item.get("type")
    if kind not in cam.OPERATIONS:
        raise _bad(
            f"Unknown operation type {kind!r}.",
            join_path(path, "type"),
            f"Types: {', '.join(cam.OPERATIONS)}.",
        )
    spec = cam.OPERATIONS[kind]
    fields = _plan_fields({**cam._COMMON, **spec.fields})
    allowed = {"none": (), "edges": ("edges",)}.get(spec.on, ("faces",))
    for noun in ("faces", "edges"):
        if item.get(noun) is not None and noun not in allowed:
            raise _bad(
                f"A {kind} takes no {noun}.",
                join_path(path, noun),
                f"It works on: {', '.join(allowed) or 'the whole part'}.",
            )
    if kind == "engrave":
        fields["sketch"] = "text"
    return fields, spec.on in ("faces", "edges") and not item.get("sketch")


def _tool_fields(item: dict, path: str) -> tuple[dict, bool]:
    kind = item.get("type")
    if kind not in cam_tools.SHAPES:
        raise _bad(
            f"Unknown tool type {kind!r}.", join_path(path, "type"), f"Types: {', '.join(cam_tools.SHAPES)}."
        )
    return {k: v for k, v in _plan_fields(cam_tools.FIELDS).items() if k != "type"}, False


def _stock(raw, convert, path):
    unknown = sorted(set(raw) - set(cam._STOCK))
    if unknown:
        raise _bad(f"Unknown field(s): {', '.join(unknown)}.", path, f"Fields: {', '.join(cam._STOCK)}.")
    return {k: convert(v, "length", join_path(path, k)) for k, v in raw.items()}


def _sketches(args) -> list[str]:
    return [item["sketch"] for item in args.get("operations") or () if item.get("sketch")]


def _compile_cam(node: FeatureNode, state: CompileState):
    a = node.args
    operations = [
        {**item, "sketch": RefName(item["sketch"])} if item.get("sketch") else item
        for item in _filled(a["operations"])
    ]
    kwargs = {
        "operations": operations,
        "tools": [dict(t) for t in a["tools"]],
        "stock": dict(a["stock"]) if a.get("stock") else None,
        "picture_path": a.get("picture"),
        "output_path": a.get("path"),
        "name": node.id,
        **{k: a.get(k) for k in ("material", "side", "origin", "post", "inches", "max_speed", "show")},
    }
    state.open_sketch = None
    return [OpCall("cam.cam_job", kwargs)], 0


def _describe_operation(name: str) -> str:
    spec = cam.OPERATIONS[name]
    on = {"none": (), "edges": ("edges",), "holes": ("faces?",)}.get(spec.on, (spec.on,))
    if name == "engrave":
        on = ("edges | sketch",)
    return f"{spec.summary} {', '.join((*on, *spec.fields))}".strip()


def specs() -> dict:
    made = [
        OpSpec(
            name="fem",
            model=FemOp,
            produces="action",
            compile=_compile_fem,
            result_key=None,
            summary="Stress, vibration, buckling or heat analysis of the part. Put it last; loads by type below.",
            doc_types=_PART,
            fields={"mesh_size": "length"},
            selectors={"fixed": "faces", "report": "faces"},
            normalize={
                "loads": _with_faces("loads", _load_fields),
                "refine": _with_faces("refine", lambda item, path: ({"size": "length"}, True)),
            },
            variants={name: _describe_load(name) for name in fem.LOADS},
        ),
        OpSpec(
            name="cam",
            model=CamOp,
            produces="action",
            compile=_compile_cam,
            result_key=None,
            summary=(
                "Machine the part: stock, tools, operations, a check for cuts into the part, and G-code. Put it last. "
                f"Every operation also takes {', '.join(cam._COMMON)}. Tools: {', '.join(cam_tools.SHAPES)}, "
                f"with {', '.join(k for k in cam_tools.FIELDS if k not in ('type', 'name', 'number'))}. "
                f"Stock: {', '.join(cam._STOCK)}."
            ),
            doc_types=_PART,
            normalize={
                "operations": _with_faces("operations", _operation_fields, ("faces", "edges")),
                "tools": _with_faces("tools", _tool_fields, ()),
                "stock": _stock,
            },
            soft_refs=_sketches,
            variants={name: _describe_operation(name) for name in cam.OPERATIONS},
        ),
    ]
    return {spec.name: spec for spec in made}


__all__ = ["specs"]
