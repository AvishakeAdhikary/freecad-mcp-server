"""Analysis, simulation, machining, exports and shared use, live."""

from __future__ import annotations

import math
import struct

import pytest

pytestmark = pytest.mark.live

ARM = """
features:
  - {id: Arm, op: primitive, type: box, length: 200, width: 20, height: 10}
  - {id: Arm_Material, op: material, material: Steel-S235JR}
"""


def size_of(png: bytes) -> tuple[int, int]:
    assert png.startswith(b"\x89PNG")
    return struct.unpack(">II", png[16:24])


def test_the_picture_shows_the_model_without_a_window(cad):
    cad.plan(ARM)
    cad.ok("get_view", view="standard", labels="faces")
    width, height = size_of(cad.pictures[0])
    assert width > 300
    assert height > 200
    assert len(cad.pictures[0]) > 5000  # not an empty background


def test_a_cantilever_bends_as_the_textbook_says(cad):
    cad.plan(ARM)
    result = cad.ok(
        "fem_analysis",
        fixed={"select": "left"},
        loads=[{"type": "force", "faces": {"select": "right"}, "value": 100, "direction": "-z"}],
    )
    modulus, inertia = 210000, 20 * 10**3 / 12
    expected = 100 * 200**3 / (3 * modulus * inertia)
    assert result["max_displacement_mm"]["max"] == pytest.approx(expected, rel=0.03)
    assert result["reaction_n"][2] == pytest.approx(100, rel=0.01)


def test_a_cam_job_cuts_the_part_and_nothing_more(cad, tmp_path):
    cad.plan(
        "features:\n"
        "  - {id: Plate, op: primitive, type: box, length: 60, width: 40, height: 10}\n"
        "  - {id: Pocket, op: primitive, type: box, length: 30, width: 20, height: 4, at: [15, 10, 6], cut: true}\n"
    )
    program = tmp_path / "plate.nc"
    job = cad.ok(
        "cam_job",
        material="aluminium",
        stock={"margin": 3, "top": 1},
        tools=[{"type": "endmill", "diameter": 6}],
        operations=[
            {"type": "face"},
            {"type": "pocket", "faces": {"of": "Pocket", "normal": "+Z"}},
            {"type": "profile"},
        ],
        output_path=str(program),
    )
    assert job["check"]["cut_into_part_mm"] == 0
    code = program.read_text().split()
    assert "M3" in code
    assert code.index("M3") < code.index("M5")
    assert {"M2", "M30"} & set(code)


def test_a_study_leaves_nothing_beside_the_part(cad, tmp_path):
    settings = "App.ParamGet('User parameter:BaseApp/Preferences/Mod/Fem/General')"
    names = ("UseTempDirectory", "UseBesideDirectory")
    before = cad.ok(
        "execute_python", code=f"result = [{settings}.GetBool(n, n == 'UseTempDirectory') for n in {names}]"
    )
    cad.ok("execute_python", code=f"[{settings}.SetBool(n, v) for n, v in zip({names}, (False, True))]")
    try:
        cad.plan(ARM)
        cad.ok("save_document", file_path=str(tmp_path / "Arm.FCStd"))
        cad.ok(
            "fem_analysis",
            fixed={"select": "left"},
            loads=[{"type": "force", "faces": {"select": "right"}, "value": 100, "direction": "-z"}],
        )
        assert [p.name for p in tmp_path.iterdir()] == ["Arm.FCStd"]
    finally:
        cad.ok(
            "execute_python", code=f"[{settings}.SetBool(n, v) for n, v in zip({names}, {before['result']})]"
        )


def _facing(cad, pattern: str, margin: float) -> dict:
    cad.plan("features:\n  - {id: Plate, op: primitive, type: box, length: 60, width: 40, height: 10}\n")
    return cad(
        "cam_job",
        material="aluminium",
        stock={"margin": margin, "top": 1},
        # Two tools: FreeCAD must not have to guess which one the first operation uses.
        tools=[{"type": "endmill", "diameter": 6}, {"type": "endmill", "diameter": 10}],
        operations=[{"type": "face", "pattern": pattern, "tool": 1}],
    )


@pytest.mark.parametrize("margin", [0, 3])
@pytest.mark.parametrize("pattern", ["zigzag", "one_way", "spiral"])
def test_facing_clears_the_whole_top(cad, pattern, margin):
    answer = _facing(cad, pattern, margin)
    if pattern == "one_way" and not answer["ok"]:
        assert answer["error"]["code"] == "UNSUPPORTED_CAPABILITY"
        assert "26.3" in answer["error"]["message"]
        version = cad.ok("get_freecad_info")["freecad_version"]
        assert int(str(version).split(".")[0]) < 26
        return
    assert answer["ok"], answer
    check = answer["data"]["check"]
    assert check["cut_into_part_mm"] == 0
    # Facing leaves the sides alone. The check forgives one cell, 0.25 mm, next to the walls.
    beside = ((60 + 2 * margin) * (40 + 2 * margin) - 60.5 * 40.5) * 10 if margin else 0
    assert check["left_mm3"] == pytest.approx(beside, abs=3)


ROUNDED = """
features:
  - {id: Base_Sketch, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}
  - {id: Base, op: extrude, profile: Base_Sketch, depth: 10}
  - {id: Round, op: fillet, radius: 2, edges: {of: Base, direction: z, near: [0, 0, 5]}}
  - {id: Bevel, op: chamfer, distance: 3, edges: {direction: z, near: [80, 60, 5]}}
"""


def test_rounded_edges_survive_every_way_of_changing_the_part(cad):
    def volume(depth):
        return (80 * 60 - (4 - math.pi) - 4.5) * depth

    def measured():
        assert not cad.ok("rebuild_document")["feature_errors"]
        return cad.ok("analyze_model", analysis_type="mass_properties")["volume_mm3"]

    cad.plan(ROUNDED)
    assert measured() == pytest.approx(volume(10), rel=1e-6)
    for depth in (20, 35, 12):
        cad.ok("modify_dimension", name="Length@Base", value=depth)
        assert measured() == pytest.approx(volume(depth), rel=1e-6)
    cad.ok("history", action="undo")
    assert measured() == pytest.approx(volume(35), rel=1e-6)
    refused = cad("modify_dimension", name="Radius@Round", value=500)
    assert refused["error"]["code"] == "REBUILD_FAILED"
    assert measured() == pytest.approx(volume(35), rel=1e-6)  # and the rollback kept the edges


def test_a_step_export_holds_the_same_solid(cad, tmp_path):
    cad.plan(ARM)
    cad.ok("save_document", file_path=str(tmp_path / "Arm.FCStd"))
    cad.ok("export_document", formats=["STEP", "STL"], output_path=str(tmp_path / "Arm"))
    result = cad.ok(
        "compare_documents", document_a=str(tmp_path / "Arm.FCStd"), document_b=str(tmp_path / "Arm.step")
    )
    assert result["passed"] is True, result
    assert (tmp_path / "Arm.stl").stat().st_size > 500


def test_python_errors_are_reported_and_leave_the_server_alive(cad):
    cad.plan(ARM)
    assert cad.ok("execute_python", code="result = len(App.ActiveDocument.Objects)")["result"] > 0
    broken = cad("execute_python", code="1 / 0")
    assert not broken["ok"]
    assert "ZeroDivisionError" in str(broken["error"])
    cad.ok("analyze_model")


def test_two_agents_on_one_freecad_keep_their_own_document(cad, freecad):
    from freecad_mcp.bridge.client import FreeCADSession, Operations
    from freecad_mcp.util.result import ToolError

    other = FreeCADSession(freecad.config)
    try:
        documents = Operations(other, "documents")
        mine = cad.plan(ARM) and cad.ok("list_documents")["documents"]
        documents.new_document(other, "part")
        assert len(cad.ok("analyze_model", analysis_type="bodies")["bodies"]) == 1  # still the arm
        documents.close_document(other)  # closes its own, not ours
        assert cad.ok("list_documents")["documents"] == mine
        with pytest.raises(ToolError, match="another client"):  # it has none left
            documents.close_document(other)
        assert cad.ok("list_documents")["documents"] == mine
        documents.activate_document(other, mine[0]["title"])  # asking for it by name is fine
        cad.ok("analyze_model")
    finally:
        other.shutdown()


def test_unsaved_work_is_not_closed_without_saying_so(cad):
    cad.plan(ARM)
    refused = cad("close_document", save=True)
    assert refused["error"]["code"] == "NO_FILE_PATH"  # there is no file yet to save it in
    assert cad.ok("close_document")["discarded_unsaved_changes"]


def test_a_whole_session_over_stdio(tmp_path):
    """The server as a client starts it: its own process, talking MCP over stdin and stdout."""
    import asyncio
    import json
    import os
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def session():
        parameters = StdioServerParameters(
            command=sys.executable, args=["-m", "freecad_mcp"], env=dict(os.environ), cwd=str(tmp_path)
        )
        async with stdio_client(parameters) as (read, write), ClientSession(read, write) as client:
            await client.initialize()
            tools = (await client.list_tools()).tools
            prompts = (await client.list_prompts()).prompts
            answer = await client.call_tool("execute_cad_plan", {"plan": ARM})
            picture = await client.call_tool("get_view", {})
            await client.call_tool("close_document", {})
            return tools, prompts, json.loads(answer.content[0].text), picture.content

    tools, prompts, answer, picture = asyncio.run(session())
    assert len(tools) == 65
    assert len(prompts) == 10
    assert answer["status"] == "done"
    assert [c.type for c in picture] == ["text", "image"]
