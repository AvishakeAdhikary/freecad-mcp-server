"""Validate a parsed plan and resolve it into the IR.

Problems are collected per feature rather than stopping at the first one, so
``inspect_cad_plan`` can report everything wrong with a plan in one round trip.
"""

from __future__ import annotations

import difflib
from dataclasses import replace
from typing import get_args

from pydantic import BaseModel, ValidationError

from ..util import units
from . import expressions, registry
from .errors import DslError, join_path
from .expressions import ANGLE, LENGTH, Quantity
from .ir import FeatureNode, PlanIR, frozen
from .nested import WithSelectors
from .schema import SUPPORTED_VERSIONS, PlanSpec
from .selectors import build as build_selector

_MAX_PROBLEMS = 25


class PlanInvalid(DslError):
    """One or more problems; ``details['problems']`` lists them all."""

    def __init__(self, problems: list[DslError]):
        first = problems[0]
        more = f" (+{len(problems) - 1} more)" if len(problems) > 1 else ""
        super().__init__(
            first.code,
            first.message + more,
            hint=first.hint,
            path=first.path,
            details={"problems": [p.as_problem() for p in problems[:_MAX_PROBLEMS]]},
        )
        self.problems = problems


def _fields_at(model, loc: list) -> list[str]:
    """The field names a mapping at ``loc`` of ``model`` may have, when that is one known model."""
    for part in loc:
        if not isinstance(part, str):
            continue  # a list index: the item type is already unwrapped
        field = model.model_fields.get(part)
        model = _model_in(field.annotation) if field is not None else None
        if model is None:
            return []
    return sorted(f.alias or name for name, f in model.model_fields.items())


def _model_in(annotation):
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    found = [m for m in map(_model_in, get_args(annotation)) if m is not None]
    return found[0] if len(found) == 1 else None


def schema_problems(exc: ValidationError, model, prefix: str = "") -> list[DslError]:
    """pydantic errors -> DslErrors with plan paths and plain messages."""
    problems = []
    for error in exc.errors(include_url=False):
        loc = [part for part in error["loc"] if not (isinstance(part, str) and part.startswith("function-"))]
        path = join_path(prefix, *loc)
        kind = error["type"]
        if kind == "extra_forbidden":
            known = _fields_at(model, loc[:-1])
            message = f"Unknown field '{loc[-1]}'."
            near = difflib.get_close_matches(str(loc[-1]), known, 1)
            hint = f"Did you mean '{near[0]}'? " if near else ""
            hint += f"Fields here: {', '.join(known)}." if known else "describe_cad_ops lists the fields."
        elif kind == "missing":
            message, hint = f"Missing required field '{loc[-1]}'.", ""
        else:
            message, hint = error["msg"].removeprefix("Value error, "), ""
        problems.append(DslError("DSL_SCHEMA_INVALID", message, hint=hint, path=path or None))
    return problems


_KIND = {LENGTH: "length", ANGLE: "angle"}


class _Parameters:
    """Lazy parameter evaluation with cycle detection."""

    def __init__(self, raw: dict, unit_mm: float):
        self._raw = raw
        self._unit_mm = unit_mm
        self._values: dict[str, Quantity] = {}
        self._stack: list[str] = []
        #: ``name -> FreeCAD expression``, each after the parameters it needs.
        self.formulas: dict[str, str] = {}

    def resolve(self, name: str) -> Quantity:
        if name in self._values:
            return self._values[name]
        if name not in self._raw:
            raise DslError(
                "DSL_UNDEFINED_REFERENCE",
                f"Unknown parameter '{name}'.",
                hint=f"Defined parameters: {', '.join(sorted(self._raw)) or 'none'}.",
            )
        if name in self._stack:
            cycle = " -> ".join([*self._stack[self._stack.index(name) :], name])
            raise DslError("DSL_CIRCULAR_DEPENDENCY", f"Parameters refer to each other: {cycle}.")
        self._stack.append(name)
        try:
            value = expressions.evaluate(self._raw[name], self.resolve, self._unit_mm)
        finally:
            self._stack.pop()
        self._values[name] = value
        self.formulas[name] = expressions.to_freecad(
            self._raw[name], self.resolve, self._unit_mm, _KIND.get(value.dim, "scalar")
        )
        return value

    def all(self) -> dict[str, Quantity]:
        for name in self._raw:
            self.resolve(name)
        return dict(self._values)


def normalize(raw: dict) -> PlanIR:
    """Validate ``raw`` (from :func:`~.parser.load_plan`) and build the IR (unordered)."""
    version = raw.get("version", 1)
    if version not in SUPPORTED_VERSIONS:
        raise DslError(
            "DSL_VERSION_UNSUPPORTED",
            f"Plan version {version!r} is not supported.",
            hint=f"Set version: {SUPPORTED_VERSIONS[-1]}.",
            path="version",
        )
    try:
        spec = PlanSpec.model_validate(raw)
    except ValidationError as exc:
        raise PlanInvalid(schema_problems(exc, PlanSpec)) from None

    try:
        unit = units.parse_unit(spec.units)
    except units.UnknownUnitError as exc:
        raise DslError("DSL_UNIT_INVALID", str(exc), path="units") from None
    unit_mm = units.TO_MM[unit]

    problems: list[DslError] = []
    params = _Parameters(dict(spec.parameters), unit_mm)
    try:
        resolved = params.all()
    except DslError as exc:
        problems.append(exc if exc.path else _at(exc, "parameters"))
        resolved = {}

    nodes: list[FeatureNode] = []
    seen: dict[str, int] = {}
    for position, feature in enumerate(spec.features):
        prefix = join_path("features", position)
        try:
            node = _normalize_feature(feature, position, prefix, params, unit_mm, spec.document.type)
        except PlanInvalid as exc:
            problems.extend(exc.problems)
            continue
        except DslError as exc:
            problems.append(exc if exc.path else _at(exc, prefix))
            continue
        if node.id in seen:
            problems.append(
                DslError(
                    "DSL_DUPLICATE_ID",
                    f"Feature id '{node.id}' is used more than once (also features[{seen[node.id]}]).",
                    hint="Each feature needs a unique id.",
                    path=join_path(prefix, "id"),
                )
            )
            continue
        seen[node.id] = position
        nodes.append(node)

    if problems:
        raise PlanInvalid(problems)

    nodes = _with_soft_refs(nodes)

    return PlanIR(
        version=spec.version,
        document=frozen(spec.document.model_dump()),
        units=unit.value,
        unit_mm=unit_mm,
        parameters=frozen({k: (q.value, q.dim) for k, q in resolved.items()}),
        nodes=tuple(nodes),
        verification=frozen(_verification(spec, params, unit_mm)),
        execution=frozen(spec.execution.model_dump()),
        formulas=tuple(
            (name, text, resolved[name].value) for name, text in params.formulas.items() if name in resolved
        ),
    )


def _with_soft_refs(nodes: list[FeatureNode]) -> list[FeatureNode]:
    """Add ordering dependencies for name fields that turned out to be plan ids.

    A field such as a pattern's ``features`` or a sketch's ``plane`` may name a
    plan feature or something already in the model (``"XY_Plane"``). Only
    the plan ids order the plan; deps are not part of a node's hash, so plans
    without such references keep their ``plan_id``.
    """
    ids = {node.id for node in nodes}
    out = []
    for node in nodes:
        spec = registry.get(node.op)
        if spec.soft_refs is None:
            out.append(node)
            continue
        extra = [ref for ref in spec.soft_refs(node.args) if ref in ids and ref != node.id]
        if extra:
            node = replace(node, deps=tuple(dict.fromkeys([*node.deps, *extra])))
        out.append(node)
    return out


def _at(exc: DslError, path: str) -> DslError:
    return DslError(exc.code, exc.message, hint=exc.hint, path=path, details=exc.details)


def _normalize_feature(feature: dict, position: int, prefix: str, params, unit_mm: float, doc_type: str):
    op_spec = registry.get(feature.get("op"))
    if doc_type not in op_spec.doc_types:
        raise DslError(
            "DSL_UNSUPPORTED_OP",
            f"op '{op_spec.name}' does not apply to a {doc_type} document.",
            path=join_path(prefix, "op"),
        )
    try:
        model = op_spec.model.model_validate(feature)
    except ValidationError as exc:
        raise PlanInvalid(schema_problems(exc, op_spec.model, prefix)) from None

    links: dict[str, dict] = {}

    def convert(value, kind: str, path: str):
        try:
            result = expressions.to_field(expressions.evaluate(value, params.resolve, unit_mm), kind, unit_mm)
            if isinstance(value, str) and expressions.names_in(value):
                text = expressions.to_freecad(value, params.resolve, unit_mm, kind)
                links[path.removeprefix(f"{prefix}.")] = {"expression": text, "value": result}
        except DslError as exc:
            raise _at(exc, exc.path or path) from None
        return result

    args: dict = {}
    selectors: dict = {}
    for name, value in model:
        if name in {"id", "op", "after"}:
            continue
        path = join_path(prefix, name)
        if value is None:
            continue
        if name in op_spec.selectors:
            selectors[name] = _selector(op_spec.selectors[name], value, convert, path)
        elif name in op_spec.normalize:
            normalized = op_spec.normalize[name](value, convert, path)
            if isinstance(normalized, WithSelectors):
                selectors.update(normalized.selectors)
                normalized = normalized.value
            args[name] = normalized
        elif name in op_spec.fields:
            args[name] = convert(value, op_spec.fields[name], path)
        else:
            args[name] = value

    _rectangle_links(args.get("entities"), links)
    deps: list[str] = []
    profile_refs: tuple[str, ...] = ()
    if op_spec.profile_field:
        profile_refs = (args[op_spec.profile_field],)
        deps.append(args[op_spec.profile_field])
    deps.extend(sel.of for sel in selectors.values() if sel.of)
    if op_spec.refs is not None:
        deps.extend(op_spec.refs(args))
    deps.extend(model.after)
    return FeatureNode(
        id=model.id,
        op=op_spec.name,
        position=position,
        args=frozen(args),
        selectors=frozen(selectors),
        deps=tuple(dict.fromkeys(deps)),
        profile_refs=profile_refs,
        links=frozen(links),
    )


def _rectangle_links(entities, links: dict) -> None:
    """A rectangle's corners become its width and height, which is what the sketch dimensions."""
    for i, entity in enumerate(entities or ()):
        kind = entity.get("entity_type")
        if kind not in ("rectangle", "center_rectangle"):
            continue
        for size, axis in (("width", "x"), ("height", "y")):
            ends = (f"{axis}1", f"{axis}2") if kind == "rectangle" else (f"c{axis}", f"{axis}1")
            found = {end: links.get(f"entities[{i}].{end}") for end in ends}
            if not any(found.values()):
                continue
            links.pop(f"entities[{i}].{ends[1]}", None)
            low, high = sorted(ends, key=lambda end: entity[end])
            text = {
                end: link["expression"] if link else f"{entity[end]:.12g} mm" for end, link in found.items()
            }
            formula = text[high] if entity[low] == 0 and not found[low] else f"({text[high]}) - ({text[low]})"
            value = entity[high] - entity[low]
            if kind == "center_rectangle":
                formula, value = f"({formula}) * 2", value * 2
            links[f"entities[{i}].{size}"] = {"expression": formula, "value": value}


def _selector(kind: str, spec, convert, path: str):
    near = None
    if spec.near is not None:
        near = [convert(v, "length", join_path(path, "near", i)) for i, v in enumerate(spec.near)]
    radius = convert(spec.radius, "length", join_path(path, "radius")) if spec.radius is not None else None
    return build_selector(kind, spec.model_dump(), near=near, radius=radius, path=path)


def _verification(spec: PlanSpec, params, unit_mm: float) -> dict:
    expect = spec.verification.expect
    out: dict = {"rebuild": spec.verification.rebuild, "max_errors": expect.max_errors}
    if expect.bodies is not None:
        out["bodies"] = expect.bodies
    if expect.volume is not None:
        try:
            quantity = expressions.evaluate(expect.volume.value, params.resolve, unit_mm)
        except DslError as exc:
            raise _at(exc, "verification.expect.volume.value") from None
        if quantity.dim is not None:
            raise DslError(
                "DSL_UNIT_INVALID",
                "volume is given as a plain number in plan units cubed.",
                path="verification.expect.volume.value",
            )
        out["volume_mm3"] = quantity.value * unit_mm**3
        out["volume_tolerance"] = expect.volume.tolerance
    return out
