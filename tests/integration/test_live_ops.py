"""Every plan op and variant, built in FreeCAD. The plans are in :mod:`op_cases`."""

from __future__ import annotations

import struct
import zlib

import pytest
from op_cases import FOLDED, MATE_CASES, PART_CASES, REFUSED, SHEET_CASES

pytestmark = pytest.mark.live


def part(features: str) -> str:
    return "document: {type: part, mode: new}\nunits: mm\nfeatures:\n" + features


@pytest.mark.parametrize("name", list(PART_CASES))
def test_part_ops(cad, name):
    features, volume = PART_CASES[name]
    verify = cad.plan(part(features))["verify"]
    assert verify["ok"], verify
    if volume is not None:
        assert verify["body"]["volume_mm3"] == pytest.approx(volume, rel=1e-3)


@pytest.mark.parametrize("name", list(SHEET_CASES))
def test_sheet_metal_ops(cad, addon, name):
    addon("sheet_metal")
    verify = cad.plan(part(SHEET_CASES[name]))["verify"]
    assert verify["ok"], verify
    assert verify["body"]["volume_mm3"] > 11999.9
    assert verify["body"]["faces"] > 6  # no longer the bare sheet


@pytest.mark.parametrize("name", list(REFUSED))
def test_what_freecad_cannot_do_is_refused(cad, name):
    answer = cad("execute_cad_plan", plan=part(REFUSED[name]))
    assert answer["error"]["code"] == "UNSUPPORTED_CAPABILITY"


@pytest.fixture(scope="module")
def parts(client, tmp_path_factory):
    """Part files for the assemblies: a bored base, a pin, a block and a slotted plate."""
    cad = client
    folder = tmp_path_factory.mktemp("parts")
    shapes = {
        "Base": "  - {id: B, op: primitive, type: box, length: 40, width: 30, height: 10}\n"
        "  - {id: H, op: hole, on: {of: B, select: top}, at: [20, 15, 10], diameter: 10, through_all: true}\n",
        "Pin": "  - {id: P, op: primitive, type: cylinder, radius: 5, height: 30}\n",
        "Other": "  - {id: B, op: primitive, type: box, length: 20, width: 20, height: 20}\n",
        "Slotted": "  - {id: B, op: primitive, type: box, length: 60, width: 30, height: 10}\n"
        "  - {id: S, op: sketch, on: {of: B, select: top}, entities: "
        "[{type: slot, x1: 15, y1: 15, x2: 45, y2: 15, radius: 5}]}\n"
        "  - {id: C, op: cut, profile: S, through_all: true}\n",
    }
    for name, features in shapes.items():
        path = (folder / f"{name}.FCStd").as_posix()
        cad.plan(part(features + f"  - {{id: Save, op: save, path: '{path}'}}\n"))
    cad("close_document", close_all=True)
    return folder.as_posix()


def assembly(parts: str, *wanted: str) -> str:
    files = {"Pin_2": "Pin", "Third": "Other"}
    text = "document: {type: assembly, mode: new}\nunits: mm\nfeatures:\n"
    for n, name in enumerate(wanted):
        place = "fixed: true" if n == 0 else f"position: [{70 * n}, 0, 0]"
        text += f"  - {{id: {name}, op: component, file: '{parts}/{files.get(name, name)}.FCStd', {place}}}\n"
    return text


@pytest.mark.parametrize("kind", list(MATE_CASES))
def test_mates(cad, parts, kind):
    fields = MATE_CASES[kind]
    names = ["Base", *(n for n in ("Slotted", "Other", "Third", "Pin", "Pin_2") if f"of: {n}," in fields)]
    cad.plan(assembly(parts, *names) + f"  - {{id: The_Mate, op: mate, type: {kind}, {fields}}}\n")
    report = cad.ok("analyze_assembly", analysis_type="mate_diagnostics")
    assert {m["status"] for m in report["mates"]} == {"ok"}, report


def test_explode(cad, parts):
    steps = "steps: [{components: [Pin], direction: {of: Base, select: top}, distance: 50}]"
    cad.plan(assembly(parts, "Base", "Pin") + f"  - {{id: Apart, op: explode, {steps}}}\n")
    assert cad.ok("exploded_view", action="list")["views"]


@pytest.fixture
def picture(tmp_path):
    """A small PNG, written without an image library."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\0" + bytes([200, 40, 40] * 16) for _ in range(16))
    header = struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0)
    path = tmp_path / "logo.png"
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )
    return path.as_posix()


BODY = "  - {id: Block, op: primitive, type: box, length: 40, width: 30, height: 20}\n"


def test_output_ops(cad, tmp_path, picture):
    out = tmp_path.as_posix()
    (tmp_path / "stamp.py").write_text("doc = FreeCAD.ActiveDocument\nresult = doc.Name\n", encoding="utf-8")
    cad.plan(
        part(
            BODY
            + f"""
  - {{id: Loose, op: primitive, type: box, at: [100, 0, 0], length: 5, width: 5, height: 5, merge: false}}
  - {{id: Props, op: properties, properties: {{PartNo: T-1}}}}
  - {{id: Studio, op: scene, element: scene, settings: {{background_type: plain, background_top_color: '#ffffff'}}}}
  - {{id: Logo, op: decal, image: '{picture}', faces: {{of: Block, select: top}}, settings: {{width: 10}}}}
  - {{id: Shot, op: render, action: final, path: '{out}/shot.png', width: 320, height: 240}}
  - {{id: Stamp, op: macro, file: '{out}/stamp.py'}}
  - {{id: Single, op: body_as_part, body_index: 2, path: '{out}/single.FCStd'}}
  - {{id: Out, op: export, formats: [STEP, STL, IGES, 3MF], path: '{out}/part'}}
  - {{id: Save, op: save, path: '{out}/part.FCStd'}}
"""
        )
    )
    written = {p.name.lower() for p in tmp_path.iterdir()}
    assert {"shot.png", "single.fcstd", "part.step", "part.stl", "part.3mf", "part.fcstd"} <= written
    for op in (
        f"{{id: Scan, op: mesh, file: '{out}/part.stl'}}",
        f"{{id: Skin, op: surface, type: from_mesh, file_path: '{out}/part.stl'}}",
    ):
        cad.plan(part(f"  - {op}\n"))


def test_split_line_where_bodies_cross(cad):
    cad.plan(
        part(
            BODY
            + "  - {id: Post, op: primitive, type: cylinder, at: [20, 15, 10], radius: 5, height: 30, merge: false}\n"
            "  - {id: Split, op: curve, type: split_line, kind: intersection, "
            "faces: {of: Block, select: top}, bodies: {of: Post}}\n"
        )
    )


def test_studies(cad, tmp_path):
    out = tmp_path.as_posix()
    answer = cad.plan(
        part(
            BODY
            + f"""
  - {{id: Study, op: fem, material: Steel-S235JR, fixed: {{select: bottom}}, loads: [{{type: force, faces: {{select: top}}, value: 500, direction: x}}]}}
  - {{id: Mill, op: cam, material: aluminium, stock: {{margin: 3, top: 1}}, tools: [{{type: endmill, diameter: 6}}], operations: [{{type: face}}, {{type: profile}}], path: '{out}/block.nc'}}
"""
        )
    )
    assert answer["ok"]
    assert "M3" in (tmp_path / "block.nc").read_text(encoding="utf-8")


def test_drawing_ops(cad, tmp_path):
    model = (tmp_path / "plate.FCStd").as_posix()
    cad.plan(
        part(
            "  - {id: Plate, op: primitive, type: box, length: 80, width: 60, height: 8}\n"
            "  - {id: Hole, op: hole, on: {of: Plate, select: top}, at: [20, 20, 8], diameter: 8, through_all: true}\n"
            f"  - {{id: Save, op: save, path: '{model}'}}\n"
        )
    )
    cad.plan(f"""
document: {{type: drawing, mode: new}}
units: mm
features:
  - {{id: Paper, op: sheet, size: A2, scale: [1, 1], projection: first}}
  - {{id: Top, op: view, view: top, model: '{model}', position: [100, 300]}}
  - {{id: Front, op: view, view: front, model: '{model}', position: [100, 200]}}
  - {{id: Cut, op: view, view: section, position: [250, 300], section_line: [80, 300, 80, 330]}}
  - {{id: Dims, op: annotate, action: model_dimensions}}
  - {{id: Marks, op: annotate, action: center_marks}}
  - {{id: Call, op: annotate, action: hole_callout, point: [84, 290]}}
  - {{id: Width, op: annotate, action: dimension, point: [60, 200, 140, 200]}}
  - {{id: Note, op: annotate, action: note, text: DEBURR ALL EDGES, point: [60, 120]}}
  - {{id: T_General, op: table, type: general, data: [[A, B], ["1", "2"]], at: [30, 100]}}
  - {{id: T_Bom, op: table, type: bom, view: Front, at: [30, 80]}}
  - {{id: T_Hole, op: table, type: hole, view: Top, anchor: top_right}}
  - {{id: T_Rev, op: table, type: revision, data: [[A, First issue, 2026-12-30, QA]]}}
  - {{id: T_Tol, op: table, type: general_tolerance, tolerance_class: m, at: [30, 60]}}
  - {{id: Out, op: export, formats: [PDF, DXF, SVG], path: '{tmp_path.as_posix()}/sheet'}}
""")
    kinds = {p.suffix.lower() for p in tmp_path.iterdir() if p.stem.startswith("sheet")}
    assert {".pdf", ".dxf", ".svg"} <= kinds
    [svg] = [p for p in tmp_path.iterdir() if p.suffix.lower() == ".svg"]
    assert "Approved by:" in svg.read_text(encoding="utf-8")  # the title block, not only the views


def test_configurations(cad):
    cad.plan("parameters: {width: 40}\n" + part(BODY.replace("length: 40", "length: $width")))
    cad.ok("parameters", action="add_configuration", configuration="Long", values={"width": 80})
    cad.plan("document: {type: part, mode: active}\nfeatures: [{id: Use, op: configuration, name: Long}]")
    assert cad.ok("analyze_model", analysis_type="mass_properties")["volume_mm3"] == pytest.approx(48000)


def drawing_table(cad, tmp_path, features: str, kind: str, view: str = "front") -> list:
    """The cells of a table about a part built from ``features``."""
    model = (tmp_path / f"{kind}.FCStd").as_posix()
    cad.plan(part(features + f"  - {{id: Save, op: save, path: '{model}'}}\n"))
    cad.plan(
        "document: {type: drawing, mode: new}\nunits: mm\nfeatures:\n"
        f"  - {{id: Look, op: view, view: {view}, model: '{model}', position: [150, 150], scale: 0.5}}\n"
        f"  - {{id: List, op: table, type: {kind}, view: Look}}\n"
    )
    sheet = cad.ok("analyze_drawing")["views"][0]
    [table] = [a for a in sheet["annotations"] if a["type"] == "table"]
    return table["cells"]


def test_weld_and_cut_list_tables(cad, tmp_path):
    frame = PART_CASES["frame corner"][0]
    for kind in ("weldment_cut_list", "weld"):
        assert len(drawing_table(cad, tmp_path, frame, kind)) >= 2


def test_forming_tool_with_punch_and_bend_tables(cad, addon, tmp_path):
    addon("sheet_metal")
    tool = (tmp_path / "dimple.FCStd").as_posix()
    cad.plan(
        part(
            "  - {id: Base, op: primitive, type: box, length: 20, width: 20, height: 5}\n"
            "  - {id: Dome, op: primitive, type: cylinder, at: [10, 10, 5], radius: 5, height: 3}\n"
            f"  - {{id: Save, op: save, path: '{tool}'}}\n"
        )
    )
    cad.plan(part(FOLDED))
    [top] = cad.ok("analyze_model", analysis_type="faces", select={"select": "top"})["indices"]
    formed = SHEET_CASES["edge flange, unfold, fold"].split("  - {id: Flat")[0] + (
        f"  - {{id: Dimple, op: sheet_metal, type: forming_tool, options: {{path: '{tool}', face_index: {top}}}}}\n"
    )
    assert drawing_table(cad, tmp_path, formed, "punch")[1][:2] == ["dimple", "1"]
    flat = SHEET_CASES["edge flange, unfold, fold"].split("  - {id: Bent")[0]
    assert drawing_table(cad, tmp_path, flat, "bend", "flat_pattern")[1][2] == "90°"


def test_tab_and_slot(cad, addon):
    addon("sheet_metal")
    plates = (
        "  - {id: Floor, op: primitive, type: box, length: 100, width: 60, height: 2}\n"
        "  - {id: Wall, op: primitive, type: box, at: [0, 20, 2], length: 100, width: 2, height: 30, merge: false}\n"
    )
    cad.plan(part(plates))
    select = {"of": "Floor", "select": "top"}
    [slot] = cad.ok("analyze_model", analysis_type="faces", select=select)["indices"]
    joint = (
        "  - {id: Joint, op: sheet_metal, type: tab_and_slot, edges: {of: Wall, direction: x, near: [50, 20, 2]}, "
        f"options: {{slot_face_index: {slot}, tab_length: 8, instances: 3, slot_clearance: 0.1}}}}\n"
    )
    body = cad.plan(part(plates + joint))["verify"]["body"]
    assert body["bodies"] == 2
    assert body["volume_mm3"] == pytest.approx(12000 + 6000 + 3 * 8 * 2 * 2 - 3 * 8.2 * 2.2 * 2, rel=1e-4)
