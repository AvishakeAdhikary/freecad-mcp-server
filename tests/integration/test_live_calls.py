"""The single tools, called one by one as a client does. The operations behind them are covered in
``test_live_ops.py``; here it is their arguments, answers and hand-over from call to call."""

from __future__ import annotations

import os
from math import pi
from pathlib import Path

import pytest

pytestmark = pytest.mark.live

PLATE = "units: mm\nfeatures: [{id: Plate, op: primitive, type: box, length: 80, width: 60, height: 10}]"
PIN = "units: mm\nfeatures: [{id: Pin, op: primitive, type: cylinder, radius: 5, height: 30}]"


def volume(cad) -> float:
    return cad.ok("analyze_model", analysis_type="mass_properties")["volume_mm3"]


def face(cad, **select) -> int:
    [number] = cad.ok("analyze_model", analysis_type="faces", select=select)["indices"]
    return number


def test_connection_and_units(cad):
    assert cad.ok("connect_freecad")["version_support"]
    cad.ok("new_document", doc_type="part")
    cad.ok("set_units", unit="in")
    try:
        cad.ok("create_sketch", plane="top")
        square = {"entity_type": "rectangle", "x1": 0, "y1": 0, "x2": 1, "y2": 1}
        cad.ok("add_sketch_entities", entities=[square])
        cad.ok("extrude_feature", depth=1)
    finally:
        cad.ok("set_units", unit="mm")
    assert volume(cad) == pytest.approx(25.4**3)


def test_a_part_built_call_by_call(cad):
    cad.ok("new_document", doc_type="part")
    cad.ok("create_sketch", plane="top")
    cad.ok(
        "add_sketch_entities", entities=[{"entity_type": "rectangle", "x1": 0, "y1": 0, "x2": 70, "y2": 60}]
    )
    cad.ok("add_sketch_constraint", constraint_type="fix", points=[[0, 0]], entity_types=["point"])
    cad.ok("add_sketch_dimension", point=[35, 0], value=80)
    sketch = cad.ok("exit_sketch")
    cad.ok("edit_sketch", sketch_name=sketch["sketch"])
    base = cad.ok("extrude_feature", depth=10)["feature"]
    assert volume(cad) == pytest.approx(48000)

    hole = cad.ok(
        "create_hole", face_index=face(cad, select="top"), position=[10, 10, 10], diameter=6, through_all=True
    )
    cad.ok("create_pattern", pattern_type="linear", features_list=[hole["feature"]], count=3, spacing=20)
    drilled = 48000 - 3 * 9 * pi * 10
    assert volume(cad) == pytest.approx(drilled)

    edges = cad.ok(
        "analyze_model",
        analysis_type="edges",
        select={"of": base, "type": "straight", "direction": "z", "count": "all"},
    )
    assert len(edges["indices"]) == 4
    rounds = cad.ok("add_edge_feature", feature_type="fillet", size=4, edge_indices=edges["indices"])[
        "feature"
    ]
    rounded = drilled - (4 - pi) * 16 * 10
    assert volume(cad) == pytest.approx(rounded)

    cad.ok("edit_feature", action="suppress", feature=rounds)
    assert volume(cad) == pytest.approx(drilled)
    cad.ok("edit_feature", action="unsuppress", feature=rounds)
    cad.ok("edit_feature", action="rename", feature=rounds, new_name="Corners")
    cad.ok("set_material", material="Steel-S235JR")
    cad.ok("appearance", action="apply", color="#3366cc")
    cad.ok("add_reference_geometry", geometry_type="plane", base_plane="top", offset=25)
    assert cad.ok("rebuild_document")["feature_errors"] == 0
    assert volume(cad) == pytest.approx(rounded)


def test_shell_rib_and_dimension(cad):
    cad.plan(PLATE.replace("height: 10", "height: 40"))
    cad.ok("create_shell", thickness=5, face_indices=[face(cad, select="top")])
    hollow = 80 * 60 * 40 - 70 * 50 * 35
    assert volume(cad) == pytest.approx(hollow)
    middle = cad.ok("add_reference_geometry", geometry_type="plane", base_plane="front", offset=-30)
    cad.ok("create_sketch", plane=middle["feature"])
    cad.ok("add_sketch_entities", entities=[{"entity_type": "line", "x1": 5, "y1": 25, "x2": 25, "y2": 5}])
    cad.ok("create_rib", thickness=4)
    assert volume(cad) == pytest.approx(hollow + 20 * 20 / 2 * 4)

    cad.plan(
        "units: mm\nfeatures:\n"
        "  - {id: Outline, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 5}]}\n"
        "  - {id: Rod, op: extrude, profile: Outline, depth: 20}\n"
    )
    cad.ok("modify_dimension", name="Length@Rod", value=40)
    assert volume(cad) == pytest.approx(25 * pi * 40)


def test_sheet_metal_call(cad, addon):
    addon("sheet_metal")
    cad.ok("new_document", doc_type="part")
    cad.ok("create_sketch", plane="top")
    cad.ok(
        "add_sketch_entities", entities=[{"entity_type": "rectangle", "x1": 0, "y1": 0, "x2": 60, "y2": 40}]
    )
    cad.ok("sheet_metal_feature", feature_type="base_flange", thickness=2)
    assert volume(cad) == pytest.approx(60 * 40 * 2)
    cad.ok("sheet_metal_feature", feature_type="edge_flange", edge_point=[0, 20, 0], flange_length=15)
    assert volume(cad) > 60 * 40 * 2


def test_assembly_and_drawing_call_by_call(cad, tmp_path):
    plate, pin, assembly = ((tmp_path / f"{n}.FCStd").as_posix() for n in ("Plate", "Pin", "Joint"))
    cad.plan(PLATE)
    cad.ok("save_document", file_path=plate)
    cad.plan(PIN)
    cad.ok("save_document", file_path=pin)
    copy = (tmp_path / "Body.FCStd").as_posix()
    cad.ok("save_body_as_part", body_index=1, file_path=copy)

    cad.ok("new_document", doc_type="assembly")
    base = cad.ok("insert_component", file_path=plate, fixed=True)["component"]
    rod = cad.ok("insert_component", file_path=pin, position=[20, 20, 50])["component"]
    cad.ok(
        "add_mate",
        mate_type="coincident",
        entity_a={"component": rod, "select": "bottom"},
        entity_b={"component": base, "select": "top"},
        alignment="anti_aligned",
    )
    parts = {c["name"]: c for c in cad.ok("analyze_assembly")["components"]}
    assert parts[rod]["transform"][11] == pytest.approx(10)
    cad.ok("save_document", file_path=assembly)
    cad.ok("close_document", close_all=True)

    cad.ok("open_document", file_path=copy)
    assert volume(cad) == pytest.approx(25 * pi * 30)

    cad.ok("new_document", doc_type="drawing")
    cad.ok("create_drawing_view", view_type="front", model_path=plate, position=[100, 150])
    cad.ok("annotate_drawing", action="note", text="Break sharp edges", point=[60, 60])
    sheet = cad.ok("analyze_drawing")
    assert sheet["view_count"] == 1


def test_configuration_and_history(cad):
    cad.plan(
        "parameters: {length: 40}\nunits: mm\nfeatures: [{id: Bar, op: primitive, type: box, length: $length, width: 10, height: 10}]"
    )
    cad.ok("parameters", action="add_configuration", configuration="Long", values={"length": 90})
    cad.ok("set_configuration", name="Long")
    assert volume(cad) == pytest.approx(9000)


def test_catalogues(cad, addon):
    library = Path(os.environ["FREECAD_MCP_PARTS_LIBRARY"])
    (library / "Brackets").mkdir(exist_ok=True)
    calls = [
        {"tool": "browse_hole_standards", "args": {"hole_type": "counterbore", "standard": "ISO"}},
        {"tool": "browse_weldment_profiles", "args": {}},
        {"tool": "list_drawing_resources", "args": {}},
        {"tool": "describe_cad_ops", "args": {"ops": ["mate"]}},
        {"tool": "get_skill", "args": {"name": "cad-plans"}},
    ]
    batch = cad.ok("run_batch", calls=calls)
    assert all(r["ok"] for r in batch["results"]), batch
    cad.plan(PLATE)
    cad.ok("save_document", file_path=(library / "Brackets" / "Bracket.FCStd").as_posix())
    assert "Bracket" in str(cad.ok("browse_parts_library", folder="Brackets", query="brack"))
    addon("fasteners")
    assert "Hex" in str(cad.ok("browse_fasteners", standard="ISO"))


def test_comments_memory_and_macros(cad, tmp_path):
    cad.plan(PLATE)
    cad.ok("review_comments", action="add", text="Add a hole here", on={"select": "top"})
    assert "Add a hole here" in str(cad.ok("review_comments"))
    cad.ok("review_comments", action="resolve", comment="Comment1", reply="Done")
    assert "Add a hole here" not in str(cad.ok("review_comments"))
    assert cad.ok("manage_memory")
    macro = tmp_path / "Add_Box.FCMacro"
    macro.write_text(
        "import FreeCAD\nFreeCAD.ActiveDocument.addObject('Part::Box', 'FromMacro')\n", encoding="utf-8"
    )
    cad.ok("run_macro", file_path=macro.as_posix())
    assert "FromMacro" in str(cad.ok("analyze_model", analysis_type="features"))


def test_the_selection_needs_a_window(cad):
    cad.plan(PLATE)
    answer = cad("get_selection")
    if os.environ["FREECAD_MCP_MODE"] == "gui":
        assert answer["ok"], answer
    else:
        assert answer["error"]["code"] == "REQUIRES_GUI"
