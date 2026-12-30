"""The CAD plan DSL: parsing, expressions, schema, selectors, planning, compiling.

Pure Python throughout -- nothing here needs FreeCAD.
"""

from __future__ import annotations

import pytest

from freecad_mcp import dsl
from freecad_mcp.dsl import expressions, parser, selectors
from freecad_mcp.dsl.errors import DslError
from freecad_mcp.dsl.expressions import Quantity

BRACKET = """
version: 1
units: mm
parameters:
  width: 80
  height: 60
  t: 5mm
  hole_d: "$t * 1.6"
features:
  - id: base_sketch
    op: sketch
    plane: front
    entities:
      - {type: rectangle, x1: 0, y1: 0, x2: $width, y2: $height}
  - id: base
    op: extrude
    profile: base_sketch
    depth: $t
  - id: hole_sketch
    op: sketch
    on: {of: base, select: front}
    entities:
      - {type: circle, cx: "$width / 2", cy: "$height / 2", radius: "$hole_d / 2"}
  - id: hole
    op: cut
    profile: hole_sketch
    through_all: true
verification:
  expect: {bodies: 1}
"""


def problems(plan) -> list[dict]:
    report = dsl.inspect(plan)
    assert report["valid"] is False, report
    return report["problems"]


def codes(plan) -> set[str]:
    return {p["code"] for p in problems(plan)}


# ---------------------------------------------------------------------------
# Parser (safe YAML)
# ---------------------------------------------------------------------------


class TestParser:
    def test_yaml_json_and_objects_are_accepted(self):
        as_yaml = parser.load_plan("version: 1\nfeatures: []")
        as_json = parser.load_plan('{"version": 1, "features": []}')
        as_object = parser.load_plan({"version": 1, "features": []})
        assert as_yaml == as_json == as_object

    def test_invalid_yaml_reports_the_line(self):
        with pytest.raises(DslError) as exc:
            parser.load_plan("version: 1\nfeatures: [\n  - {id: a")
        assert exc.value.code == "DSL_YAML_INVALID"
        assert "line" in exc.value.message

    def test_aliases_are_rejected(self):
        bomb = 'a: &a ["x", "x"]\nb: [*a, *a]\n'
        with pytest.raises(DslError) as exc:
            parser.load_plan(bomb)
        assert exc.value.code == "DSL_YAML_INVALID"
        assert "alias" in exc.value.message

    def test_python_object_tags_are_rejected(self):
        with pytest.raises(DslError):
            parser.load_plan("x: !!python/object/apply:os.system ['echo hi']")

    def test_duplicate_keys_are_rejected(self):
        with pytest.raises(DslError) as exc:
            parser.load_plan("version: 1\nversion: 2\n")
        assert "Duplicate key" in exc.value.message

    def test_on_is_a_key_not_a_boolean(self):
        data = parser.load_plan("on: {of: base}\nflag: yes\nreal: true")
        assert "on" in data
        assert data["flag"] == "yes"
        assert data["real"] is True

    def test_size_cap(self):
        with pytest.raises(DslError) as exc:
            parser.load_plan("x: " + "a" * (parser.MAX_PLAN_BYTES + 1))
        assert "limit" in exc.value.message

    @pytest.mark.parametrize("bad", ["", "   ", "- a\n- b", "42", 7])
    def test_non_mapping_plans(self, bad):
        with pytest.raises(DslError) as exc:
            parser.load_plan(bad)
        assert exc.value.code == "DSL_YAML_INVALID"


# ---------------------------------------------------------------------------
# Expressions
# ---------------------------------------------------------------------------


def ev(text, params=None, unit_mm=1.0):
    params = params or {}

    def resolve(name):
        if name not in params:
            raise DslError("DSL_UNDEFINED_REFERENCE", name)
        return params[name]

    return expressions.evaluate(text, resolve, unit_mm)


class TestExpressions:
    def test_numbers_have_no_dimension(self):
        assert ev(10) == Quantity(10.0)
        assert ev("2 * (3 + 4)") == Quantity(14.0)

    def test_unit_literals(self):
        assert ev("10mm").value == pytest.approx(10)
        assert ev("1in").dim == "length"
        assert ev("1in").value == pytest.approx(25.4)
        assert ev("30deg") == Quantity(30.0, "angle")
        assert ev("1rad").value == pytest.approx(57.29578, rel=1e-6)

    def test_bare_numbers_next_to_lengths_use_plan_units(self):
        assert ev("10mm + 5").value == pytest.approx(15)  # plan unit mm
        assert ev("1in + 1", unit_mm=25.4).value == pytest.approx(50.8)

    def test_parameters(self):
        params = {"w": Quantity(80.0, "length"), "n": Quantity(4.0)}
        assert ev("$w / 2", params).value == pytest.approx(40)
        assert ev("w / n", params).value == pytest.approx(20)
        assert ev("$w / $w", params) == Quantity(1.0)

    def test_functions(self):
        assert ev("max(3mm, 5)").value == pytest.approx(5)
        assert ev("min(2, 3)") == Quantity(2.0)
        assert ev("sqrt(16)") == Quantity(4.0)
        assert ev("abs(-2mm)").value == pytest.approx(2)
        assert ev("round(2.6)") == Quantity(3.0)

    @pytest.mark.parametrize(
        "text",
        [
            "__import__('os')",
            "().__class__",
            "[1][0]",
            "a if 1 else 2",
            "lambda: 1",
            "open('x')",
            "'s'",
            "True",
            "2 ** 1000",
            "1 / 0",
            "x" * 600,
        ],
    )
    def test_unsafe_or_invalid_expressions_are_rejected(self, text):
        with pytest.raises(DslError) as exc:
            ev(text, {"a": Quantity(1.0)})
        assert exc.value.code in {"DSL_EXPRESSION_INVALID", "DSL_UNDEFINED_REFERENCE"}

    @pytest.mark.parametrize("text", ["10mm + 5deg", "2mm * 3mm", "sqrt(4mm)", "2 ** 1mm", "1 / 2mm"])
    def test_dimension_mistakes(self, text):
        with pytest.raises(DslError) as exc:
            ev(text)
        assert exc.value.code == "DSL_UNIT_INVALID"

    def test_unknown_parameter(self):
        with pytest.raises(DslError) as exc:
            ev("$nope")
        assert exc.value.code == "DSL_UNDEFINED_REFERENCE"

    def test_booleans_are_not_numbers(self):
        with pytest.raises(DslError):
            ev(True)

    def test_field_conversion(self):
        assert expressions.to_field(Quantity(10.0), "length", 1e-3) == pytest.approx(0.01)
        assert expressions.to_field(Quantity(0.02, "length"), "length", 1e-3) == 0.02
        assert expressions.to_field(Quantity(4.0), "count", 1e-3) == 4
        with pytest.raises(DslError):
            expressions.to_field(Quantity(30.0, "angle"), "length", 1e-3)
        with pytest.raises(DslError):
            expressions.to_field(Quantity(0.1, "length"), "angle", 1e-3)
        with pytest.raises(DslError):
            expressions.to_field(Quantity(2.5), "count", 1e-3)


# ---------------------------------------------------------------------------
# Schema, parameters, references
# ---------------------------------------------------------------------------


class TestValidation:
    def test_the_bracket_plan_is_valid(self):
        report = dsl.inspect(BRACKET)
        assert report["valid"] is True
        assert report["order"] == ["base_sketch", "base", "hole_sketch", "hole"]
        assert report["parameters"]["hole_d"] == {"mm": 8.0}

    def test_unsupported_version(self):
        assert codes("version: 2\nfeatures: [{id: a, op: sketch}]") == {"DSL_VERSION_UNSUPPORTED"}

    def test_unknown_fields_are_rejected_with_their_path(self):
        found = problems(
            "version: 1\nfeatures:\n  - {id: s, op: sketch, plane: front, colour: red,"
            " entities: [{type: point, x: 0, y: 0}]}"
        )
        assert found[0]["path"] == "features[0].colour"

    def test_every_problem_is_reported_at_once(self):
        plan = """
version: 1
features:
  - {id: a, op: extrude, profile: s, depth: 10, colour: red}
  - {id: b, op: sketch, plane: front, entities: [{type: circle, cx: 0, cy: 0}]}
  - {id: c, op: frobnicate}
"""
        found = problems(plan)
        assert [p["code"] for p in found] == [
            "DSL_SCHEMA_INVALID",
            "DSL_SCHEMA_INVALID",
            "DSL_UNSUPPORTED_OP",
        ]
        assert found[1]["path"] == "features[1].entities[0].radius"

    def test_missing_parameter(self):
        plan = BRACKET.replace("depth: $t", "depth: $thick")
        found = problems(plan)
        assert found[0]["code"] == "DSL_UNDEFINED_REFERENCE"
        assert found[0]["path"] == "features[1].depth"

    def test_parameter_cycles(self):
        plan = (
            "version: 1\nparameters: {a: $b, b: $a}\n"
            "features: [{id: s, op: sketch, plane: front, entities: []}]"
        )
        assert "DSL_CIRCULAR_DEPENDENCY" in codes(plan)

    def test_bad_units(self):
        assert codes(BRACKET.replace("units: mm", "units: furlong")) == {"DSL_UNIT_INVALID"}
        assert "DSL_UNIT_INVALID" in codes(BRACKET.replace("depth: $t", "depth: 30deg"))

    def test_duplicate_ids(self):
        plan = BRACKET.replace("id: hole\n", "id: base\n")
        assert "DSL_DUPLICATE_ID" in codes(plan)

    def test_undefined_reference(self):
        plan = BRACKET.replace("profile: hole_sketch", "profile: nowhere")
        assert codes(plan) == {"DSL_UNDEFINED_REFERENCE"}

    def test_profile_must_be_a_sketch(self):
        plan = BRACKET.replace("profile: hole_sketch", "profile: base")
        assert codes(plan) == {"DSL_REFERENCE_KIND"}

    def test_selector_must_target_a_solid_feature(self):
        plan = BRACKET.replace("on: {of: base, select: front}", "on: {of: base_sketch, select: front}")
        assert codes(plan) == {"DSL_REFERENCE_KIND"}

    def test_end_condition_rules(self):
        both = BRACKET.replace("through_all: true", "through_all: true\n    depth: 3")
        assert "DSL_SCHEMA_INVALID" in codes(both)
        neither = BRACKET.replace("    through_all: true\n", "")
        assert "DSL_SCHEMA_INVALID" in codes(neither)

    def test_sketch_needs_plane_or_face(self):
        plan = BRACKET.replace("    plane: front\n", "")
        assert "DSL_SCHEMA_INVALID" in codes(plan)

    def test_entity_fields_are_checked(self):
        plan = BRACKET.replace("{type: rectangle,", "{type: rectangle, radius: 3,")
        found = problems(plan)
        assert "radius" in found[0]["message"]

    def test_plan_id_is_stable_across_spellings(self):
        a = dsl.prepare(BRACKET)[0].plan_id
        b = dsl.prepare(BRACKET.replace("t: 5mm", "t: 0.005m"))[0].plan_id
        c = dsl.prepare(BRACKET.replace("depth: $t", "depth: 6"))[0].plan_id
        assert a == b
        assert a != c


# ---------------------------------------------------------------------------
# Planning and compiling
# ---------------------------------------------------------------------------


def _plan(*features: str) -> str:
    return "version: 1\nfeatures:\n" + "\n".join(f"  - {f}" for f in features)


SKETCH = "{id: %s, op: sketch, plane: front, entities: [{type: circle, cx: 0, cy: 0, radius: 5}]}"


class TestPlanner:
    def test_forward_references_reorder_with_a_warning(self):
        plan = _plan("{id: e, op: extrude, profile: s, depth: 5}", SKETCH % "s")
        report = dsl.inspect(plan)
        assert report["order"] == ["s", "e"]
        assert "declared after" in report["warnings"][0]

    def test_declaration_order_breaks_ties(self):
        plan = _plan(SKETCH % "s1", SKETCH % "s2", SKETCH % "s3")
        assert dsl.inspect(plan)["order"] == ["s1", "s2", "s3"]

    def test_cycles_name_the_loop(self):
        plan = _plan(
            "{id: a, op: extrude, profile: s, depth: 5, after: [b]}",
            "{id: b, op: extrude, profile: s, depth: 5, after: [a]}",
            SKETCH % "s",
        )
        found = problems(plan)
        assert found[0]["code"] == "DSL_CIRCULAR_DEPENDENCY"
        assert "a -> b -> a" in found[0]["message"] or "b -> a -> b" in found[0]["message"]

    def test_self_reference(self):
        assert "DSL_CIRCULAR_DEPENDENCY" in codes(
            _plan(SKETCH % "s", "{id: e, op: extrude, profile: s, depth: 5, after: [e]}")
        )


class TestCompiler:
    def test_bracket_compiles_to_existing_ops(self):
        _ir, steps = dsl.prepare(BRACKET)
        targets = [[c.target for c in step.calls] for step in steps]
        assert targets == [
            ["sketches.create_sketch", "sketches.add_entities"],
            ["features.extrude_feature"],
            ["sketches.create_sketch", "sketches.add_entities"],
            ["features.extrude_feature"],
        ]
        base = steps[1].calls[0].kwargs
        assert base["depth"] == pytest.approx(5)
        assert base["unit"] == "mm"
        hole = steps[3].calls[0].kwargs
        assert hole["feature_type"] == "cut"
        assert hole["through_all"] is True

    def test_profile_not_just_drawn_is_reopened(self):
        plan = _plan(SKETCH % "s1", SKETCH % "s2", "{id: e, op: extrude, profile: s1, depth: 5}")
        steps = dsl.prepare(plan)[1]
        assert steps[2].calls[0].target == "sketches.edit_sketch"
        assert steps[2].result_call == 1

    def test_thin_and_up_to(self):
        plan = BRACKET.replace("depth: $t", "depth: $t\n    thickness: 1")
        thin = dsl.prepare(plan)[1][1].calls[0].kwargs
        assert thin["feature_type"] == "thin"
        assert thin["thickness"] == pytest.approx(1)

        plan = BRACKET.replace("through_all: true", "up_to: {of: base, select: back}")
        cut = dsl.prepare(plan)[1][3].calls[0].kwargs
        assert cut["up_to_face_index"].name == "up_to"

    def test_verbose_inspect_shows_calls_without_connecting(self):
        report = dsl.inspect(BRACKET, verbose=True)
        assert report["compiled"][2]["calls"][0]["args"]["face_index"] == "<index of selector 'on'>"


# ---------------------------------------------------------------------------
# Selector matching (pure)
# ---------------------------------------------------------------------------


def box_faces(top=10.0):
    """An 80 x 60 x top box (mm) on the ground, numbered like FreeCAD's Face1..Face6."""
    side, front = 60 * top, 80 * top
    return [
        (1, {"planar": True, "normal": [-1, 0, 0], "point": [0, 30, top / 2], "area": side}),
        (2, {"planar": True, "normal": [1, 0, 0], "point": [80, 30, top / 2], "area": side}),
        (3, {"planar": True, "normal": [0, -1, 0], "point": [40, 0, top / 2], "area": front}),
        (4, {"planar": True, "normal": [0, 1, 0], "point": [40, 60, top / 2], "area": front}),
        (5, {"planar": True, "normal": [0, 0, -1], "point": [40, 30, 0], "area": 4800}),
        (6, {"planar": True, "normal": [0, 0, 1], "point": [40, 30, top], "area": 4800}),
    ]


def sel(kind="faces", **spec):
    near = spec.pop("near", None)
    radius = spec.pop("radius", None)
    return selectors.build(kind, spec, near=near, radius=radius, path="t")


class TestSelectors:
    @pytest.mark.parametrize(
        ("word", "index"),
        [
            ("front", 3),
            ("back", 4),
            ("top", 6),
            ("bottom", 5),
            ("right", 2),
            ("left", 1),
            ("+Z", 6),
            ("-x", 1),
        ],
    )
    def test_direction_words(self, word, index):
        assert selectors.match(sel(select=word), box_faces()) == [index]

    def test_largest_and_smallest(self):
        assert selectors.match(sel(select="largest", count="all"), box_faces()) == [5, 6]
        assert selectors.match(sel(select="smallest", count="all"), box_faces()) == [1, 2]

    def test_ties_are_ambiguous_not_guessed(self):
        with pytest.raises(DslError) as exc:
            selectors.match(sel(select="largest"), box_faces(), label="f.on")
        assert exc.value.code == "FACE_SELECTION_AMBIGUOUS"
        assert len(exc.value.details["candidates"]) == 2

    def test_near_breaks_ties(self):
        assert selectors.match(sel(select="largest", near=[40, 30, 20]), box_faces()) == [6]

    def test_two_faces_at_the_same_level_are_ambiguous(self):
        faces = [*box_faces(), (7, {"planar": True, "normal": [0, 0, 1], "point": [200, 0, 10], "area": 100})]
        with pytest.raises(DslError) as exc:
            selectors.match(sel(select="top"), faces)
        assert exc.value.code == "FACE_SELECTION_AMBIGUOUS"
        assert selectors.match(sel(select="top", count=2), faces) == [6, 7]

    def test_the_outermost_level_wins(self):
        faces = [*box_faces(), (7, {"planar": True, "normal": [0, 0, 1], "point": [200, 0, 30], "area": 100})]
        assert selectors.match(sel(select="top"), faces) == [7]

    def test_type_and_radius(self):
        faces = [
            *box_faces(),
            (7, {"cylindrical": True, "axis": [0, 0, 1], "radius": 4, "point": [40, 34, 5]}),
            (8, {"cylindrical": True, "axis": [0, 0, 1], "radius": 2, "point": [10, 12, 5]}),
        ]
        assert selectors.match(sel(type="cylindrical", radius=4), faces) == [7]
        assert selectors.match(sel(type="cylindrical", count="all"), faces) == [7, 8]

    def test_normal_filter_is_signed(self):
        assert selectors.match(sel(normal="+Z"), box_faces()) == [6]

    def test_no_match(self):
        with pytest.raises(DslError) as exc:
            selectors.match(sel(type="cylindrical"), box_faces())
        assert exc.value.code == "SELECTOR_NO_MATCH"

    def test_index_is_freecads_own_number(self):
        assert selectors.match(sel(index=3), box_faces()) == [3]
        with pytest.raises(DslError):
            selectors.match(sel(index=99), box_faces())
        with pytest.raises(DslError) as exc:
            sel(index=0)
        assert "starts at 1" in exc.value.message

    def test_edges_on_a_level(self):
        edges = [
            (1, {"start": [0, 0, 10], "end": [80, 0, 10], "mid": [40, 0, 10], "length": 80}),
            (2, {"start": [0, 0, 0], "end": [0, 0, 10], "mid": [0, 0, 5], "length": 10}),
            (3, {"start": [0, 60, 10], "end": [80, 60, 10], "mid": [40, 60, 10], "length": 80}),
            (4, {"circle": {"center": [40, 30, 10], "axis": [0, 0, 1], "radius": 4}, "length": 25}),
        ]
        assert selectors.match(sel("edges", select="top", count="all"), edges) == [1, 3, 4]
        assert selectors.match(sel("edges", type="circular"), edges) == [4]
        assert selectors.match(sel("edges", type="straight", direction="z"), edges) == [2]

    @pytest.mark.parametrize(
        "spec",
        [
            {"select": "upwards"},
            {"index": 2, "select": "top"},
            {"type": "circular"},  # an edge type on a face selector
            {"direction": "+Z"},  # faces use normal
            {},
        ],
    )
    def test_invalid_selectors(self, spec):
        with pytest.raises(DslError) as exc:
            sel(**spec)
        assert exc.value.code == "DSL_SELECTOR_INVALID"


@pytest.mark.parametrize(
    ("kind", "spec", "type_", "axis"),
    [
        ("edges", {"type": "linear", "direction": [0, 0, 5]}, "straight", (0, 0, 1)),
        ("edges", {"type": "arc"}, "circular", None),
        ("faces", {"type": "plane", "normal": [0, 3, 4]}, "planar", (0, 0.6, 0.8)),
    ],
)
def test_selectors_take_vectors_and_other_programs_words(kind, spec, type_, axis):
    from freecad_mcp.dsl.selectors import build

    selector = build(kind, spec)
    assert selector.type == type_
    assert selector.axis == (pytest.approx(axis) if axis else None)


def test_a_zero_vector_is_no_direction():
    from freecad_mcp.dsl.selectors import build

    with pytest.raises(DslError, match="no direction"):
        build("edges", {"direction": [0, 0, 0]})
