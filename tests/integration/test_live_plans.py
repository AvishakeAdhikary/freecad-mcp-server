"""Plans built in FreeCAD: volumes, positions and files, not just success flags."""

from __future__ import annotations

import math
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.live

ROOT = Path(__file__).resolve().parents[2]
PLANS = ROOT / "examples" / "plans"

BLOCK = """
units: mm
parameters: {width: 40, depth: 30, height: 20}
features:
  - {id: Block_Sketch, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: $width, y2: $depth}]}
  - {id: Block, op: extrude, profile: Block_Sketch, depth: $height}
"""


def skill_examples():
    for path in sorted((ROOT / "src" / "freecad_mcp" / "skills").glob("*/*/SKILL.md")):
        blocks = re.findall(r"```yaml\n(.*?)```", path.read_text(encoding="utf-8"), flags=re.DOTALL)
        for index, text in enumerate(blocks):
            whole = text.startswith(("document:", "project:")) and "..." not in text
            if whole and "plan_file" not in text and "C:/Work" not in text:
                yield pytest.param(text, id=f"{path.parent.name}-{index}")


@pytest.mark.parametrize("text", list(skill_examples()))
def test_every_example_in_the_skills_builds(cad, tmp_path, text):
    if text.startswith("project:"):
        text = text.replace("units: mm", f"units: mm\noutput_dir: '{tmp_path.as_posix()}'", 1)
    answer = cad.plan(text)
    if "verify" in answer:
        assert answer["verify"]["body"]["bodies"] >= 1


@pytest.mark.parametrize(
    ("name", "volume"),
    [("bracket", 37390.66), ("hole_pattern_plate", 286323.0), ("sheet_metal_box", 25281.6)],
)
def test_example_parts_have_the_right_volume(cad, addon, name, volume):
    if name == "sheet_metal_box":
        addon("sheet_metal")
    text = (PLANS / f"{name}.yaml").read_text(encoding="utf-8")
    body = cad.plan(text)["verify"]["body"]
    assert body["bodies"] == 1
    assert body["volume_mm3"] == pytest.approx(volume, rel=1e-4)


def test_a_rehearsal_predicts_the_build_and_leaves_nothing(cad):
    text = (PLANS / "bracket.yaml").read_text(encoding="utf-8")
    before = cad.ok("list_documents")["documents"]
    rehearsed = cad.ok("inspect_cad_plan", plan=text, geometry=True)["geometry"]
    assert cad.ok("list_documents")["documents"] == before
    built = cad.plan(text)["verify"]["body"]
    assert rehearsed["body"]["volume_mm3"] == pytest.approx(built["volume_mm3"])
    assert rehearsed["body"]["faces"] == built["faces"]


def test_several_mistakes_come_back_together_and_the_resume_finishes(cad):
    wrong = (
        BLOCK
        + """
  - {id: Soft_Edges, op: fillet, radius: 25, edges: {of: Block, type: straight, direction: z, count: all}}
  - {id: Bore, op: hole, on: {of: Block, type: cylindrical}, at: [20, 15, 20], diameter: 5, through_all: true}
"""
    )
    first = cad("execute_cad_plan", plan=wrong)
    assert first["status"] == "partial"
    assert first["failed"] == "Soft_Edges"
    assert 14 < first["error"]["suggestion"]["largest_working_mm"] < 15
    assert [p["id"] for p in first["also_failing"]] == ["Bore"]
    fixed = wrong.replace("radius: 25", "radius: 5").replace("type: cylindrical", "select: top")
    second = cad.plan(fixed, resume_from=first["execution_id"])
    expected = 40 * 30 * 20 - 20 * (100 - math.pi * 25) - math.pi * 2.5**2 * 20
    assert second["verify"]["body"]["volume_mm3"] == pytest.approx(expected, rel=1e-6)


def test_near_picks_the_face_the_point_lies_on(cad):
    """The far end of a long face is nearer to a small face's centre than to its own."""
    cad.plan(
        "features:\n"
        "  - {id: Rail, op: primitive, type: box, length: 400, width: 10, height: 10}\n"
        "  - {id: Foot, op: primitive, type: box, length: 10, width: 10, height: 30, at: [0, 10, 0]}\n"
    )
    found = cad.ok("analyze_model", analysis_type="faces", select={"normal": "+Z", "near": [2, 2, 10]})[
        "entities"
    ]
    assert found[0]["area"] == pytest.approx(4000)


def test_the_seam_of_a_hole_is_not_an_edge_to_pick(cad):
    cad.plan(
        BLOCK
        + "  - {id: Bore, op: hole, on: {of: Block, select: top}, at: [20, 15, 20], diameter: 8, through_all: true}\n"
    )
    select = {"type": "linear", "direction": [0, 0, 1], "count": "all"}
    found = cad.ok("analyze_model", analysis_type="edges", select=select)
    assert len(found["indices"]) == 4  # the block's corners


def test_a_cylinder_takes_a_diameter_that_stays_a_parameter(cad):
    text = "parameters: {d: 10}\nfeatures:\n  - {id: Pin, op: primitive, type: cylinder, diameter: $d, height: 20}\n"
    assert cad.plan(text)["verify"]["body"]["volume_mm3"] == pytest.approx(math.pi * 25 * 20)
    cad.ok("parameters", action="set", values={"d": 20})
    volume = cad.ok("analyze_model", analysis_type="mass_properties")["volume_mm3"]
    assert volume == pytest.approx(math.pi * 100 * 20)


def test_parameters_resize_and_history_takes_it_back(cad):
    cad.plan(BLOCK)
    cad.ok("parameters", action="set", values={"width": 80})
    volume = lambda: cad.ok("analyze_model", analysis_type="mass_properties")["volume_mm3"]  # noqa: E731
    assert volume() == pytest.approx(80 * 30 * 20)
    cad.ok("history", action="undo")
    assert volume() == pytest.approx(40 * 30 * 20)


def test_assembly_mates_put_the_pin_where_it_belongs(cad, tmp_path):
    text = (PLANS / "two_part_assembly.yaml").read_text(encoding="utf-8")
    cad.plan(text.replace("units: mm", f"units: mm\noutput_dir: '{tmp_path.as_posix()}'", 1))
    parts = {c["name"]: c for c in cad.ok("analyze_assembly")["components"]}
    assert parts["PIN-P0002_Pin-1"]["transform"][9:12] == pytest.approx([40, 30, 12], abs=1e-3)
    assert not cad.ok("analyze_assembly", analysis_type="interference")["interferences"]
    diagnostics = cad.ok("analyze_assembly", analysis_type="mate_diagnostics")
    assert (diagnostics["mate_count"], diagnostics["error_count"]) == (2, 0)


def test_a_failed_mate_does_not_blame_the_good_ones(cad, tmp_path):
    """The scan works in a copy; its components must still find their part files."""
    part = (tmp_path / "Block.FCStd").as_posix()
    cad.plan(BLOCK + f"  - {{id: Save, op: save, path: '{part}'}}\n")
    top = "{of: Block_1, kind: face, select: top}"
    answer = cad(
        "execute_cad_plan",
        plan="document: {type: assembly, mode: new}\nfeatures:\n"
        f"  - {{id: Block_1, op: component, file: '{part}', fixed: true}}\n"
        f"  - {{id: Block_2, op: component, file: '{part}', position: [90, 0, 0]}}\n"
        "  - {id: Wrong, op: mate, type: concentric, entities: [{of: Block_2, kind: face, type: cylindrical}, "
        f"{top}]}}\n"
        f"  - {{id: Right, op: mate, type: distance, distance: 5, entities: "
        f"[{{of: Block_2, kind: face, select: bottom}}, {top}]}}\n",
    )
    assert answer["failed"] == "Wrong"
    assert not answer.get("also_failing"), answer


def test_a_project_writes_numbered_files_and_exports(cad, tmp_path):
    text = (PLANS / "drawing_package.yaml").read_text(encoding="utf-8")
    cad.plan(text.replace("units: mm", f"units: mm\noutput_dir: '{tmp_path.as_posix()}'", 1))
    files = {p.name: p.stat().st_size for p in tmp_path.rglob("*") if p.is_file()}
    assert {"BRK-P0001_Mounting_Bracket.FCStd", "BRK-P0001_Mounting_Bracket_Drawing.FCStd"} <= set(files)
    assert files["BRK-P0001_Mounting_Bracket_RevB.step"] > 1000
    pdf = next(p for p in tmp_path.rglob("*.pdf"))
    assert pdf.read_bytes().startswith(b"%PDF")
    views = cad.ok("analyze_drawing")
    assert views["view_count"] == 3


def test_the_gearbox_project_seats_its_cover_and_shaft(cad, tmp_path):
    text = (PLANS / "project_gearbox.yaml").read_text(encoding="utf-8")
    cad.plan(text.replace("units: mm", f"units: mm\noutput_dir: '{tmp_path.as_posix()}'", 1))
    files = [p.name for p in tmp_path.rglob("*.FCStd")]
    assert len(files) == 6, files
    assert len(list(tmp_path.rglob("*.step"))) == len(list(tmp_path.rglob("*.pdf"))) == 1
    gearbox = next(d["title"] for d in cad.ok("list_documents")["documents"] if d["type"] == "ASSEMBLY")
    cad.ok("activate_document", title=gearbox)
    parts = {c["name"]: c for c in cad.ok("analyze_assembly")["components"]}
    cover = next(c for name, c in parts.items() if "Cover" in name)
    assert cover["transform"][9:12] == pytest.approx([0, 0, 60], abs=1e-3)
    shaft = next(c for name, c in parts.items() if "Shaft" in name)
    assert (shaft["transform"][9], shaft["transform"][11]) == pytest.approx((0, 30), abs=1e-3)
    assert not cad.ok("analyze_assembly", analysis_type="interference")["interferences"]


def test_a_fastener_comes_from_the_library(cad, addon, tmp_path):
    addon("fasteners")
    cad.plan(BLOCK + f"  - {{id: Save, op: save, path: '{(tmp_path / 'Block.FCStd').as_posix()}'}}\n")
    cad.plan(
        "document: {type: assembly, mode: new}\nfeatures:\n"
        f"  - {{id: Block_1, op: component, file: '{(tmp_path / 'Block.FCStd').as_posix()}', fixed: true}}\n"
        "  - {id: Bolt_1, op: fastener, standard: ISO, category: Hex head, part: ISO 4017, size: M8, length: 40,"
        f" position: [20, 15, 60], target_dir: '{tmp_path.as_posix()}'}}\n"
    )
    assert len(cad.ok("analyze_assembly")["components"]) == 2


CROSSING_SHEETS = """
document: {type: part, mode: new}
features:
  - {id: Flat, op: sketch, plane: front, entities: [{type: line, x1: -10, y1: 0, x2: 10, y2: 0}]}
  - {id: Flat_Sheet, op: surface, type: extrude, sketch: Flat, depth: 20}
  - {id: Upright, op: sketch, plane: front, entities: [{type: line, x1: 0, y1: -10, x2: 0, y2: 10}]}
  - {id: Upright_Sheet, op: surface, type: extrude, sketch: Upright, depth: 20}
"""


def test_a_mutual_trim_keeps_the_corner_beside_the_point(cad):
    trim = "  - {id: Trim, op: surface_edit, type: trim, trim_kind: mutual, "
    trim += "bodies: {type: sheet, count: all}, keep_faces: {near: [-5, -10, 3]}}\n"
    cad.plan(CROSSING_SHEETS + trim)
    faces = cad.ok("analyze_model", analysis_type="any_faces")["faces"]
    assert sorted(f["point"] for f in faces) == [[-5, -10, 0], [0, -10, 5]]
    assert [f["area"] for f in faces] == [pytest.approx(200)] * 2


def test_a_lofted_surface_follows_its_one_guide(cad):
    cad.plan("""
document: {type: part, mode: new}
features:
  - {id: Far, op: plane, base: right, offset: 20}
  - {id: Start, op: sketch, plane: right, entities: [{type: line, x1: 0, y1: 0, x2: 10, y2: 0}]}
  - {id: End, op: sketch, plane: Far, entities: [{type: line, x1: 0, y1: 0, x2: 10, y2: 0}]}
  - {id: Guide, op: sketch, plane: top, entities: [{type: arc, x1: 0, y1: 0, xm: 10, ym: 4, x2: 20, y2: 0}]}
  - {id: Skin, op: surface, type: loft, profiles: [Start, End], guides: [Guide]}
""")
    mids = [e["mid"] for e in cad.ok("analyze_model", analysis_type="any_edges")["edges"]]
    for expected in ([0, 5, 0], [20, 5, 0], [10, 4, 0]):
        assert any(math.dist(mid, expected) < 1e-3 for mid in mids), mids
