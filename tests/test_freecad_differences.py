"""What FreeCAD releases do differently, with stand-ins for their objects."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from freecad_mcp.cad import fem_mesh
from freecad_mcp.cad.ops import cam
from freecad_mcp.cad.references import rebuild, same_elements
from freecad_mcp.util.result import ToolError

# -- Gmsh ---------------------------------------------------------------------


@pytest.mark.parametrize("attribute", ["model_file", "temp_file_geo"])
def test_the_gmsh_input_file_is_found_under_both_names(attribute):
    assert fem_mesh._input_file(SimpleNamespace(**{attribute: "/work/shape.geo"})) == "/work/shape.geo"


def test_older_mesher_files_stay_in_our_own_folder():
    used = []
    tool = SimpleNamespace(get_tmp_file_paths=lambda param_working_dir=None: used.append(param_working_dir))
    fem_mesh._keep_in(tool, "/work")
    tool.get_tmp_file_paths()
    assert used == ["/work"]


def test_the_newer_mesher_is_left_alone():
    def choose():  # it asks the mesh object for the folder
        raise AssertionError

    tool = SimpleNamespace(get_tmp_file_paths=choose)
    fem_mesh._keep_in(tool, "/work")
    assert tool.get_tmp_file_paths is choose


# -- facing -------------------------------------------------------------------


@pytest.mark.parametrize(("there", "module"), [(object(), "MillFacing"), (None, "MillFace")])
def test_facing_uses_the_operation_this_freecad_has(monkeypatch, there, module):
    monkeypatch.setattr(cam.importlib.util, "find_spec", lambda name: there)
    assert cam._module_of(cam.OPERATIONS["face"]) == module
    assert cam._module_of(cam.OPERATIONS["profile"]) == "Profile"


def _old_facing(pattern):
    def model(*spans):
        boxes = [SimpleNamespace(ZMin=low, ZMax=high) for low, high in spans]
        return SimpleNamespace(Shape=SimpleNamespace(Faces=[SimpleNamespace(BoundBox=b) for b in boxes]))

    low, high = model((0, 0), (5, 5)), model((0, 10), (10, 10), (7, 7))  # a wall reaches the top as well
    builder = cam._Builder.__new__(cam._Builder)
    builder.job = SimpleNamespace(Model=SimpleNamespace(Group=[low, high]))
    builder.bounds = SimpleNamespace(ZMax=10.0)
    op = SimpleNamespace(BoundaryShape="Boundbox", setExpression=lambda *_: None)
    builder._face(op, {"label": "operations[0]", "pattern": pattern}, SimpleNamespace(diameter=6))
    return op, high


@pytest.mark.parametrize(
    ("pattern", "theirs", "beyond"), [("zigzag", "ZigZag", 3), ("spiral", "Offset", 1.5)]
)
def test_the_older_facing_clears_the_outline_of_the_stock(pattern, theirs, beyond):
    op, highest = _old_facing(pattern)
    assert (op.BoundaryShape, op.ClearingPattern) == ("Stock", theirs)
    assert op.Base == [(highest, ("Face2",))]
    assert op.ExtraOffset == beyond  # past the edge, for the corners
    assert op.FinalDepth == 10


@pytest.mark.parametrize("name", ["Tool Tip", "Drill Tip"])
def test_the_drill_tip_option_is_found_under_both_names(name):
    op = SimpleNamespace(getEnumerationsOfProperty=lambda _: ["None", name, f"2x {name}"])
    assert cam._tip_option(op) == name


def test_one_way_facing_is_refused_where_freecad_has_none():
    with pytest.raises(ToolError, match=r"26\.3") as caught:
        _old_facing("one_way")
    assert caught.value.code == "UNSUPPORTED_CAPABILITY"


def test_the_job_shows_only_the_tool_in_use_while_an_operation_is_made():
    seen = []
    builder = cam._Builder.__new__(cam._Builder)
    builder.job = SimpleNamespace(Tools=SimpleNamespace(Group=["mill", "drill"]))

    def create(label, parentJob):
        seen.append(list(parentJob.Tools.Group))
        raise RuntimeError("no")

    with pytest.raises(RuntimeError):
        builder._create(SimpleNamespace(Create=create), "Drill", SimpleNamespace(controller="drill"))
    assert seen == [["drill"]]
    assert builder.job.Tools.Group == ["mill", "drill"]  # also after an error


# -- edges that lose their name -----------------------------------------------


class Edge:
    def __init__(self, key):
        self.key = key

    def hashCode(self):
        return self.key % 2  # collisions, as real hashes have

    def isSame(self, other):
        return self.key == other.key


def shape(faces: dict[str, list[int]], edges: list[int], edge_names: str):
    """``faces``: internal name to edge keys. ``edges``: the keys in FreeCAD's order."""
    names = {f"Face{i}": name for i, name in enumerate(faces, start=1) if name}
    names |= {f"Edge{i}": f"{edge_names}{i}" for i in range(1, len(edges) + 1)}
    return SimpleNamespace(
        Edges=[Edge(k) for k in edges],
        Faces=[SimpleNamespace(Edges=[Edge(k) for k in keys]) for keys in faces.values()],
        ElementReverseMap=names,
    )


OLD = shape({"left": [1, 2], "front": [1, 3], "top": [2, 3]}, [1, 2, 3], "old")


def test_an_edge_is_known_by_its_two_faces_even_when_the_numbers_move():
    new = shape({"top": [2, 3], "left": [1, 2], "front": [1, 3]}, [3, 1, 2], "new")
    assert same_elements(OLD, new, ["Edge1", "Edge3"]) == ["Edge2", "Edge1"]
    assert same_elements(OLD, new, ["Face1"]) == ["Face2"]


@pytest.mark.parametrize(
    "faces",
    [
        {"left": [1, 2, 4], "front": [1, 3, 4], "top": [2, 3]},  # two edges between the same faces
        {"left": [1, 2], "other": [1, 3], "top": [2, 3]},  # the face is gone
        {"left": [1, 2], "": [1, 3], "top": [2, 3]},  # a face without a name proves nothing
    ],
)
def test_an_edge_that_is_not_certain_is_not_guessed(faces):
    assert same_elements(OLD, shape(faces, [1, 2, 3, 4], "new"), ["Edge1"]) is None


class Document:
    """A pad and a fillet on it. The pad's edges lose their names on the first recompute."""

    def __init__(self, after):
        self.count, self.after = 0, after
        self.pad = SimpleNamespace(Name="Pad", Shape=OLD, isValid=lambda: True, isDerivedFrom=lambda t: False)
        self.fillet = SimpleNamespace(
            Name="Fillet", Base=(self.pad, ["Edge1"]), isDerivedFrom=lambda t: t == "PartDesign::DressUp"
        )
        self.Objects = [self.pad, self.fillet]

    def getObject(self, name):
        return next((o for o in self.Objects if o.Name == name), None)

    def recompute(self, *_):
        self.count += 1
        if self.count == 1 and self.after:
            self.pad.Shape = self.after
            self.fillet.Base = (self.pad, ["?Edge1"])
        return 7


def test_rebuild_sets_a_lost_edge_again():
    doc = Document(shape({"top": [2, 3], "left": [1, 2], "front": [1, 3]}, [3, 1, 2], "new"))
    assert rebuild(doc) == 7
    assert doc.fillet.Base[1] == ["Edge2"]
    assert doc.count == 2


def test_rebuild_leaves_an_uncertain_edge_broken():
    doc = Document(shape({"left": [1, 2], "other": [1, 3], "top": [2, 3]}, [1, 2, 3], "new"))
    rebuild(doc)
    assert doc.fillet.Base[1] == ["?Edge1"]


def test_a_clean_rebuild_costs_one_recompute():
    doc = Document(None)
    rebuild(doc)
    assert doc.count == 1
