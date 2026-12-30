"""The extended DSL: every op compiles to the right ops function, generators expand
correctly, describe_cad_ops matches the registry, and plan files load from disk."""

from __future__ import annotations

import json

import pytest
import yaml

from freecad_mcp import dsl
from freecad_mcp.dsl.describe import EXAMPLES, GROUPS, describe
from freecad_mcp.dsl.errors import DslError
from freecad_mcp.dsl.expand import MAX_EXPANDED, expand_plan
from freecad_mcp.dsl.registry import REGISTRY
from freecad_mcp.dsl.steps import RefName, StepResult
from freecad_mcp.tools import plans

HEAD = "version: 1\ndocument: {mode: active}\nunits: mm\nfeatures:\n"
BASE = (
    "  - {id: Base_Sketch, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}\n"
    "  - {id: Base_Plate, op: extrude, profile: Base_Sketch, depth: 10}\n"
)


def compiled(features: str, head: str = HEAD, base: str = BASE) -> dict:
    _ir, steps = dsl.prepare(head + base + features)
    return {s.node_id: s for s in steps}


def targets(step) -> list[str]:
    return [call.target for call in step.calls]


def error_of(plan) -> DslError:
    with pytest.raises(DslError) as error:
        dsl.prepare(plan)
    return error.value


# ---------------------------------------------------------------------------
# op -> ops function
# ---------------------------------------------------------------------------

PART_OPS = [
    ("{id: Offset_Plane, op: plane, base: top, offset: 25}", ["features.add_reference_geometry"]),
    ("{id: Center_Axis, op: axis, between: [front, right]}", ["features.add_reference_geometry"]),
    ("{id: Ref_Point, op: point, at: [0, 0, 0]}", ["features.add_reference_geometry"]),
    ("{id: Mount_Hole, op: hole, on: {of: Base_Plate, select: front}, at: [10, 10, 10], diameter: 6, "
     "through_all: true}", ["features.create_hole"]),
    ("{id: Set_Width, op: dimension, name: 'D1@Base_Sketch', length: 90}", ["features.modify_dimension"]),
    ("{id: Hide, op: edit, action: suppress, feature: Base_Plate}", ["features.edit_feature"]),
    ("{id: Use_Long, op: configuration, name: Long}", ["documents.set_configuration"]),
    ("{id: Props, op: properties, properties: {PartNo: X-1, Revision: A}}", ["documents.set_custom_properties"]),
    ("{id: Step_Out, op: export, formats: [STEP], path: 'C:/w/x.STEP'}", ["documents.export_document"]),
    ("{id: Studio, op: scene, element: background, action: update, settings: {type: plain}}", ["rendering.scene"]),
    ("{id: Logo, op: decal, image: 'C:/a/l.png', faces: {of: Base_Plate, select: front}}", ["rendering.decal"]),
    ("{id: Hero, op: render, action: final, path: 'C:/w/h.png', width: 100, height: 100}", ["rendering.render"]),
    ("{id: Stamp, op: macro, file: 'C:/m/s.FCMacro'}", ["scripting.run_macro"]),
    ("{id: Split, op: body_as_part, body_index: 1, path: 'C:/w/b.FCStd'}", ["assemblies.save_body_as_part"]),
]  # fmt: skip


@pytest.mark.parametrize(("feature", "expected"), PART_OPS, ids=lambda v: v if isinstance(v, str) else None)
def test_part_ops_compile_to_their_ops_function(feature, expected):
    steps = compiled(f"  - {feature}\n")
    node_id = yaml.safe_load(feature)["id"]
    assert targets(steps[node_id]) == expected


def test_hole_and_pattern_reference_their_features():
    steps = compiled(
        "  - {id: Mount_Hole, op: hole, on: {of: Base_Plate, select: front}, at: [10, 10, 10], diameter: 6.6, "
        "through_all: true}\n"
        "  - {id: Hole_Row, op: pattern, type: linear, features: [Mount_Hole], count: 4, spacing: 20}\n"
    )
    pattern = steps["Hole_Row"].calls[0].kwargs
    assert pattern["features"] == [RefName("Mount_Hole")]  # resolved to its tree name at run time
    assert pattern["spacing"] == pytest.approx(20)
    assert steps["Mount_Hole"].calls[0].kwargs["diameter"] == pytest.approx(6.6)


def test_sketch_constraints_and_dimensions_follow_the_entities():
    steps = compiled(
        "  - id: Profile_Sketch\n    op: sketch\n    plane: top\n"
        "    entities: [{type: rectangle, x1: 0, y1: 0, x2: 50, y2: 20}]\n"
        "    constraints: [{type: horizontal, points: [[25, 0]]}]\n"
        "    dimensions: [{at: [25, 0], value: 50}, {at: [0, 10], value: 30, angle: true}]\n"
    )
    assert targets(steps["Profile_Sketch"]) == [
        "sketches.create_sketch",
        "sketches.add_entities",
        "sketches.add_constraint",
        "sketches.add_dimension",
        "sketches.add_dimension",
    ]


def test_sketch_on_a_plan_plane_depends_on_it():
    ir, _ = dsl.prepare(
        HEAD + BASE + "  - {id: Offset_Plane, op: plane, base: top, offset: 25}\n"
        "  - {id: Top_Sketch, op: sketch, plane: Offset_Plane, entities: [{type: circle, cx: 0, cy: 0, radius: 5}]}\n"
    )
    node = next(n for n in ir.nodes if n.id == "Top_Sketch")
    assert "Offset_Plane" in node.deps
    assert ir.order.index("Offset_Plane") < ir.order.index("Top_Sketch")


def test_sweep_loft_and_rib():
    steps = compiled(
        "  - {id: Path_Sketch, op: sketch, plane: front, entities: [{type: line, x1: 0, y1: 0, x2: 0, y2: 50}]}\n"
        "  - {id: Profile_Sketch, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 3}]}\n"
        "  - {id: Handle, op: sweep, profile: Profile_Sketch, path: Path_Sketch}\n"
        "  - {id: Top_Sketch, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 6}]}\n"
        "  - {id: Transition, op: loft, profiles: [Profile_Sketch, Top_Sketch]}\n"
        "  - {id: Rib_Sketch, op: sketch, plane: right, entities: [{type: line, x1: 0, y1: 0, x2: 10, y2: 10}]}\n"
        "  - {id: Gusset, op: rib, profile: Rib_Sketch, thickness: 3}\n"
    )
    assert "features.extrude_feature" in targets(steps["Handle"])
    assert "features.extrude_feature" in targets(steps["Transition"])
    assert targets(steps["Gusset"])[-1] == "features.create_rib"


def test_sheet_metal_types_compile():
    head = "version: 1\ndocument: {mode: active}\nunits: mm\nfeatures:\n"
    base = (
        "  - {id: Blank_Sketch, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}\n"
        "  - {id: Sheet, op: base_flange, profile: Blank_Sketch, thickness: 1.5, bend_radius: 1.5}\n"
    )
    steps = compiled("  - {id: Flat, op: sheet_metal, type: flat_pattern}\n", head=head, base=base)
    assert targets(steps["Flat"]) == ["sheetmetal.sheet_metal_feature"]
    assert steps["Flat"].calls[0].kwargs["feature_type"] == "flat_pattern"


def test_assembly_explode_chains_the_created_view():
    head = "version: 1\ndocument: {type: assembly, mode: active}\nunits: mm\nfeatures:\n"
    base = (
        "  - {id: Housing_1, op: component, file: 'C:/p/h.FCStd', fixed: true}\n"
        "  - {id: Pin_1, op: component, file: 'C:/p/p.FCStd'}\n"
    )
    steps = compiled(
        "  - {id: Exploded, op: explode, steps: [{components: [Pin_1], direction: {of: Housing_1, kind: edge, "
        "index: 4}, distance: 50}]}\n",
        head=head,
        base=base,
    )
    calls = steps["Exploded"].calls
    assert [c.target for c in calls] == ["exploded.exploded_view", "exploded.exploded_view"]
    assert any(isinstance(v, StepResult) for v in calls[1].kwargs.values())


def test_drawing_documents_take_views_annotations_and_save():
    head = "version: 1\ndocument: {type: drawing, mode: new}\nunits: mm\nfeatures:\n"
    steps = compiled(
        "  - {id: Front_View, op: view, view: front, model: 'C:/p/h.FCStd', position: [100, 100], scale: 0.5}\n"
        "  - {id: Model_Dims, op: annotate, action: model_dimensions}\n"
        "  - {id: Save, op: save, path: 'C:/p/h.FCStd'}\n",
        head=head,
        base="",
    )
    assert targets(steps["Front_View"]) == ["drawings.add_view"]
    assert targets(steps["Model_Dims"]) == ["annotations.annotate"]
    assert targets(steps["Save"]) == ["documents.save_document"]


def test_document_type_rules_are_enforced():
    error = error_of(HEAD + BASE + "  - {id: V, op: view, view: front}\n")
    assert error.code == "DSL_UNSUPPORTED_OP"
    assert "part document" in error.message


# ---------------------------------------------------------------------------
# generators
# ---------------------------------------------------------------------------


def raw_plan(features: list) -> dict:
    return {"version": 1, "document": {"mode": "active"}, "units": "mm", "features": features}


SKETCH = {
    "op": "sketch",
    "plane": "front",
    "entities": [{"type": "circle", "cx": "$i * 10", "cy": 0, "radius": 2}],
}


class TestGenerators:
    def test_repeat_with_start_and_step(self):
        out = expand_plan(raw_plan([{"repeat": {"count": 3, "as": "i", "start": 2, "step": 5},
                                     "features": [{**SKETCH, "id": "Hole_{i}_Sketch"}]}]))  # fmt: skip
        ids = [f["id"] for f in out["features"]]
        assert ids == ["Hole_2_Sketch", "Hole_7_Sketch", "Hole_12_Sketch"]

    def test_for_each_values_and_rows(self):
        out = expand_plan(
            raw_plan(
                [
                    {"for_each": {"as": "d", "values": [6, 8]}, "features": [{**SKETCH, "id": "S_{d}"}]},
                    {
                        "for_each": {"values": [{"x": 1, "y": 2}, {"x": 3, "y": 4}]},
                        "features": [{**SKETCH, "id": "P_{x}_{y}"}],
                    },
                ]
            )
        )
        assert [f["id"] for f in out["features"]] == ["S_6", "S_8", "P_1_2", "P_3_4"]

    def test_nested_generators_and_expressions_see_the_variable(self):
        plan = raw_plan(
            [
                {"repeat": {"count": 2, "as": "i"},
                 "features": [{"repeat": {"count": 2, "as": "j"}, "features": [{**SKETCH, "id": "S_{i}_{j}"}]}]},
            ]
        )  # fmt: skip
        ir, _ = dsl.prepare(plan)
        assert [n.id for n in ir.nodes] == ["S_0_0", "S_0_1", "S_1_0", "S_1_1"]
        circle = next(n for n in ir.nodes if n.id == "S_1_0").args["entities"][0]
        assert circle["cx"] == pytest.approx(10)  # $i * 10 mm

    def test_duplicate_ids_after_expansion_are_reported(self):
        plan = raw_plan([{"repeat": {"count": 2, "as": "i"}, "features": [{**SKETCH, "id": "Same"}]}])
        assert error_of(plan).code in ("DSL_DUPLICATE_ID", "DSL_SCHEMA_INVALID")

    def test_expansion_bombs_are_refused(self):
        plan = raw_plan(
            [{"repeat": {"count": 400, "as": "i"},
              "features": [{"repeat": {"count": 400, "as": "j"}, "features": [{**SKETCH, "id": "S_{i}_{j}"}]}]}]
        )  # fmt: skip
        error = error_of(plan)
        assert str(MAX_EXPANDED) in error.message or error.code == "DSL_SCHEMA_INVALID"

    def test_bad_generator_shapes(self):
        assert (
            error_of(raw_plan([{"repeat": {"count": "x", "as": "i"}, "features": []}])).code
            == "DSL_SCHEMA_INVALID"
        )
        assert error_of(raw_plan([{"for_each": {"as": "1bad", "values": [1]}, "features": []}])).code == (
            "DSL_SCHEMA_INVALID"
        )

    def test_plans_without_generators_are_unchanged(self):
        plan = HEAD + BASE
        before = dsl.load_plan(plan)
        assert expand_plan(before) == before


# ---------------------------------------------------------------------------
# describe_cad_ops and plan files
# ---------------------------------------------------------------------------


class TestDescribe:
    def test_every_op_is_grouped_and_has_a_parsable_example(self):
        grouped = [op for ops in GROUPS.values() for op in ops]
        assert sorted(grouped) == sorted(REGISTRY)
        for name, example in EXAMPLES.items():
            data = yaml.safe_load(example)
            assert data["op"] == name
            assert data["id"][0].isupper()

    def test_fields_types_units_and_defaults(self):
        hole = describe(["hole"])["ops"]["hole"]
        assert hole["fields"]["diameter"] == {"type": "number|expr", "unit": "plan units", "required": True}
        assert hole["fields"]["through_all"]["default"] is False
        assert hole["documents"] == ["part"]

    def test_unknown_ops_are_listed(self):
        out = describe(["hole", "teleport"])
        assert out["unknown"] == ["teleport"]
        assert "hole" in out["known"]

    def test_tool_summary_and_detail(self):
        summary = json.loads(plans.describe_cad_ops())
        assert summary["ok"]
        assert "part" in summary["data"]["ops"]
        detail = json.loads(plans.describe_cad_ops(["view", "annotate"]))
        assert set(detail["data"]["ops"]) == {"view", "annotate"}


def test_plan_files_load_from_disk(tmp_path):
    path = tmp_path / "plate.yaml"
    path.write_text(HEAD + BASE, encoding="utf-8")
    report = json.loads(plans.inspect_cad_plan(str(path)))
    assert report["ok"]
    assert report["data"]["valid"]
    missing = json.loads(plans.inspect_cad_plan(str(tmp_path / "nope.yaml")))
    assert not missing["ok"] or not missing["data"].get("valid", True)


def _node(text: str, name: str, kind: str = "part"):
    ir = dsl.normalize(dsl.load_plan(f"document: {{type: {kind}}}\nunits: mm\nfeatures:\n{text}"))
    return next(n for n in ir.nodes if n.id == name)


class TestShortForms:
    """Spellings an agent reaches for first; each one saves a failed call."""

    def test_a_polyline_becomes_lines_and_later_entities_keep_their_parameters(self):
        node = _node(
            "  - {id: S, op: sketch, plane: top, entities: ["
            "{type: polyline, points: [[0, 0], [10, 0], [10, 5]], closed: true},"
            " {type: circle, cx: 5, cy: 2, radius: $r}]}\nparameters: {r: 1}\n",
            "S",
        )
        kinds = [e["entity_type"] for e in node.args["entities"]]
        assert kinds == ["line", "line", "line", "circle"]
        assert node.args["entities"][2]["x2"] == 0
        assert list(node.links) == ["entities[3].radius"]

    def test_a_spline_takes_pairs_or_a_flat_list(self):
        plan = "  - {{id: S, op: sketch, plane: top, entities: [{{type: spline, points: {}}}]}}\n"
        pairs, flat = (
            _node(plan.format(p), "S").args["entities"][0]["points"]
            for p in ("[[0, 0], [5, 3], [9, 0]]", "[0, 0, 5, 3, 9, 0]")
        )
        assert tuple(pairs) == tuple(flat) == (0, 0, 5, 3, 9, 0)

    def test_a_date_stays_text(self):
        plan = dsl.load_plan("properties: {Checked: 2026-12-30}")
        assert plan["properties"]["Checked"] == "2026-12-30"

    def test_an_offset_plane_and_a_two_plane_axis_may_name_their_type(self):
        text = "  - {id: P, op: plane, type: offset, base: top, offset: 5}\n"
        text += "  - {id: A, op: axis, type: two_planes, between: [front, right]}\n"
        assert dsl.inspect("document: {type: part}\nunits: mm\nfeatures:\n" + text)["valid"]

    def test_an_explode_direction_is_a_word_or_a_face(self):
        parts = "  - {id: A, op: component, file: a.FCStd}\n  - {id: B, op: component, file: b.FCStd}\n"
        step = "  - {{id: E, op: explode, steps: [{{components: [B], direction: {}, distance: 9}}]}}\n"
        word = _node(parts + step.format("top"), "E", "assembly").args["steps"][0]["direction"]
        face = _node(parts + step.format("{of: A, select: top}"), "E", "assembly").args["steps"][0][
            "direction"
        ]
        assert word == "top"
        assert face["kind"] == "face"

    def test_a_symmetric_mate_names_its_plane(self):
        text = "  - {id: A, op: component, file: a.FCStd}\n  - {id: B, op: component, file: b.FCStd}\n"
        text += "  - {id: M, op: mate, type: symmetric, options: {plane: right}, "
        text += "entities: [{of: A, select: right}, {of: B, select: left}]}\n"
        assert _node(text, "M", "assembly").args["options"]["plane"] == "right"
