"""The bracket in ``examples/plans/bracket.yaml``, built three ways.

Each approach is a list of ``Turn(tool, input)``: the call a model writes. ``run_live.py`` makes
the calls against a real FreeCAD and records the answers; ``token_bench.py`` counts both.

A call that needs a face or edge number takes it from the ``analyze_model`` listing just before
it, by a fixed rule (``pick``), as an agent reading that listing would.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRACKET_PLAN = (ROOT / "examples" / "plans" / "bracket.yaml").read_text(encoding="utf-8")

PROMPT = (
    "Model an 80 x 60 x 8 mm steel mounting plate with a 10 mm through hole in the centre, "
    "6 mm fillets on the four vertical edges, a 1 mm chamfer on the front top edge, "
    "material S235JR and colour #3a6ea5."
)

#: The front top edge of the plate, which the chamfer goes on.
FRONT_TOP = [40, 0, 8]


@dataclass(frozen=True)
class Turn:
    tool: str
    input: dict = field(default_factory=dict)
    #: Maps the listing just read to the number arguments of this call.
    pick: Callable[[dict], dict] | None = None


def top_face(listing: dict) -> dict:
    """The largest face that looks up."""
    faces = [f for f in listing["faces"] if f.get("normal") == [0.0, 0.0, 1.0]]
    return {"face_index": max(faces, key=lambda f: f.get("area", 0.0))["i"]}


def corner_edges(listing: dict) -> dict:
    """The straight vertical edges at the plate's corners."""
    return {"edge_indices": [e["i"] for e in listing["edges"] if e.get("length") == 8.0]}


def nearest_edge(listing: dict) -> dict:
    """The edge whose middle is closest to the front top edge's."""
    return {"edge_indices": [min(listing["edges"], key=lambda e: math.dist(e["mid"], FRONT_TOP))["i"]]}


def individual_calls() -> list[Turn]:
    """One tool call per modelling step."""
    plate = {"entity_type": "rectangle", "x1": 0, "y1": 0, "x2": 80, "y2": 60}
    hole = {"entity_type": "circle", "cx": 40, "cy": 30, "radius": 5}
    return [
        Turn("new_document", {"doc_type": "part"}),
        Turn("create_sketch", {"plane": "top"}),
        Turn("add_sketch_entities", {"entities": [plate]}),
        Turn("extrude_feature", {"depth": 8}),
        Turn("analyze_model", {"analysis_type": "faces"}),
        Turn("create_sketch", pick=top_face),
        Turn("add_sketch_entities", {"entities": [hole]}),
        Turn("extrude_feature", {"feature_type": "cut", "through_all": True}),
        Turn("analyze_model", {"analysis_type": "edges", "axis": [0, 0, 1]}),
        Turn("add_edge_feature", {"feature_type": "fillet", "size": 6}, corner_edges),
        Turn("analyze_model", {"analysis_type": "edges", "near": FRONT_TOP, "limit": 3}),
        Turn("add_edge_feature", {"feature_type": "chamfer", "size": 1}, nearest_edge),
        Turn("set_material", {"material": "Steel-S235JR"}),
        Turn("appearance", {"action": "apply", "target": "part", "color": "#3a6ea5"}),
    ]


PYTHON_SCRIPT = """\
import FreeCAD as App, Part, Sketcher, Materials
from FreeCAD import Vector as V
doc = App.newDocument("Bracket")
body = doc.addObject("PartDesign::Body", "Body")

outline = body.newObject("Sketcher::SketchObject", "Plate_Sketch")
corners = [V(0, 0), V(80, 0), V(80, 60), V(0, 60)]
for i in range(4):
    outline.addGeometry(Part.LineSegment(corners[i], corners[(i + 1) % 4]), False)
for i in range(4):
    outline.addConstraint(Sketcher.Constraint("Coincident", i, 2, (i + 1) % 4, 1))
plate = body.newObject("PartDesign::Pad", "Plate")
plate.Profile, plate.Length = outline, 8
doc.recompute()

circle = body.newObject("Sketcher::SketchObject", "Hole_Sketch")
circle.Placement = App.Placement(V(0, 0, 8), App.Rotation())
circle.addGeometry(Part.Circle(V(40, 30), V(0, 0, 1), 5), False)
hole = body.newObject("PartDesign::Pocket", "Hole")
hole.Profile, hole.Type = circle, "ThroughAll"
doc.recompute()

def middle(edge):
    return edge.valueAt(sum(edge.ParameterRange) / 2)

upright = [f"Edge{i}" for i, e in enumerate(body.Shape.Edges, 1)
           if e.Curve.TypeId == "Part::GeomLine" and abs(e.tangentAt(e.FirstParameter).z) > 0.999]
corners = body.newObject("PartDesign::Fillet", "Corners")
corners.Base, corners.Radius = (hole, upright), 6
doc.recompute()

target = V(40, 0, 8)
near = min(range(len(body.Shape.Edges)), key=lambda i: middle(body.Shape.Edges[i]).distanceToPoint(target))
chamfer = body.newObject("PartDesign::Chamfer", "Top_Chamfer")
chamfer.Base, chamfer.Size = (corners, [f"Edge{near + 1}"]), 1
doc.recompute()

steel = next(m for m in Materials.MaterialManager().Materials.values() if m.Name == "Steel-S235JR")
body.ShapeMaterial = steel
result = {"volume": body.Shape.Volume, "faces": len(body.Shape.Faces),
          "invalid": [o.Name for o in doc.Objects if not o.isValid()]}
"""


def approaches() -> dict[str, list[Turn]]:
    plan = Turn("execute_cad_plan", {"plan": BRACKET_PLAN})
    return {
        "individual_calls": individual_calls(),
        "execute_python": [Turn("execute_python", {"code": PYTHON_SCRIPT})],
        "cad_plan": [plan],
        "cad_plan_with_inspect": [Turn("inspect_cad_plan", {"plan": BRACKET_PLAN}), plan],
    }
