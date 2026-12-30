"""One plan per group of op variants, each on a fresh document, with the volume it must end with.

``test_live_ops.py`` builds them in FreeCAD; ``test_op_coverage.py`` checks offline that every op
and every variant in the registry is in here (or in :data:`ELSEWHERE`, or refused on purpose).
A volume of None means the case is about surfaces, curves or references: it must build cleanly.
"""

from __future__ import annotations

from math import pi, sqrt, tan

BLOCK = """
  - {id: Block_Sketch, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}
  - {id: Block, op: extrude, profile: Block_Sketch, depth: 10}
"""
BORE = """
  - {id: Bore, op: hole, on: {of: Block, select: top}, at: [40, 30, 10], diameter: 10, through_all: true}
"""
SHEET = """
  - {id: Skin_Sketch, op: sketch, plane: front, entities: [{type: line, x1: 0, y1: 0, x2: 40, y2: 0}]}
  - {id: Skin, op: surface, type: extrude, sketch: Skin_Sketch, depth: 30}
"""
BOX = 80 * 60 * 10
DISC = 25 * pi * 10  # what the bore takes out

PART_CASES: dict[str, tuple[str, float | None]] = {
    "sketch entities": (
        """
  - id: Every_Entity
    op: sketch
    plane: top
    entities:
      - {type: line, x1: 0, y1: 0, x2: 10, y2: 0}
      - {type: centerline, x1: 0, y1: 5, x2: 10, y2: 5}
      - {type: center_rectangle, cx: 30, cy: 5, x1: 35, y1: 8}
      - {type: arc, x1: 0, y1: 20, x2: 10, y2: 20, xm: 5, ym: 24}
      - {type: arc_center, cx: 20, cy: 20, x1: 25, y1: 20, x2: 20, y2: 25}
      - {type: ellipse, cx: 40, cy: 20, x1: 48, y1: 20, x2: 40, y2: 24}
      - {type: spline, points: [[0, 40], [10, 45], [20, 40]]}
      - {type: polygon, cx: 40, cy: 40, radius: 5, sides: 6}
      - {type: slot, x1: 60, y1: 40, x2: 70, y2: 40, radius: 3}
      - {type: point, x: 60, y: 10}
  - {id: Plate_Sketch, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: 20, y2: 20}, {type: chamfer, vx: 20, vy: 20, distance: 4}]}
  - {id: Plate, op: extrude, profile: Plate_Sketch, depth: 5}
""",
        (400 - 8) * 5,
    ),
    "extrude variants": (
        BLOCK
        + """
  - {id: Pin_Sketch, op: sketch, on: {of: Block, select: top}, entities: [{type: circle, cx: 40, cy: 30, radius: 5}]}
  - {id: Pin, op: extrude, profile: Pin_Sketch, depth: 10}
  - {id: Slot_Sketch, op: sketch, on: {of: Block, select: top}, entities: [{type: rectangle, x1: 0, y1: 0, x2: 10, y2: 60}]}
  - {id: Slot, op: cut, profile: Slot_Sketch, up_to: {of: Block, select: bottom}}
  - {id: Mid_Sketch, op: sketch, plane: top, entities: [{type: rectangle, x1: 100, y1: 0, x2: 110, y2: 10}]}
  - {id: Mid, op: extrude, profile: Mid_Sketch, depth: 20, mid_plane: true, merge: false}
""",
        BOX + 25 * pi * 10 - 6000 + 2000,
    ),
    "thin and draft": (
        """
  - {id: Ring_Sketch, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: 20, y2: 20}]}
  - {id: Taper, op: extrude, profile: Ring_Sketch, depth: 10, draft: 5}
""",
        10 / 3 * (400 + (20 - 20 * tan(pi / 36)) ** 2 + 20 * (20 - 20 * tan(pi / 36))),
    ),
    "revolve, sweep, loft": (
        """
  - {id: Shaft_Sketch, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 5, y2: 20}]}
  - {id: Shaft, op: revolve, profile: Shaft_Sketch, axis: [0, 0, 0, 20]}
  - {id: Bar_Path, op: sketch, plane: front, entities: [{type: line, x1: 50, y1: 0, x2: 50, y2: 30}]}
  - {id: Bar_Section, op: sketch, plane: top, entities: [{type: circle, cx: 50, cy: 0, radius: 2}]}
  - {id: Bar, op: sweep, profile: Bar_Section, path: Bar_Path, merge: false}
  - {id: High, op: plane, base: top, offset: 12}
  - {id: Low_Square, op: sketch, plane: top, entities: [{type: rectangle, x1: 100, y1: 0, x2: 110, y2: 10}]}
  - {id: High_Square, op: sketch, plane: High, entities: [{type: rectangle, x1: 100, y1: 0, x2: 110, y2: 10}]}
  - {id: Post, op: loft, profiles: [Low_Square, High_Square], merge: false}
""",
        500 * pi + 120 * pi + 1200,
    ),
    "edges, shell, patterns": (
        BLOCK
        + """
  - {id: Hole_1, op: hole, on: {of: Block, select: top}, at: [10, 10, 10], diameter: 4, through_all: true}
  - {id: Row, op: pattern, type: linear, features: [Hole_1], count: 3, spacing: 10, direction: X}
  - {id: Hole_2, op: hole, on: {of: Block, select: top}, at: [60, 30, 10], diameter: 4, through_all: true}
  - {id: Low_End, op: point, type: coordinates, at: [50, 30, 0]}
  - {id: High_End, op: point, type: coordinates, at: [50, 30, 10]}
  - {id: Middle, op: axis, type: two_points, references: [Low_End, High_End]}
  - {id: Ring, op: pattern, type: circular, features: [Hole_2], count: 4, axis: Middle}
  - {id: Centre, op: plane, base: front, offset: -30}
  - {id: Twin, op: pattern, type: mirror, features: [Hole_1], plane: Centre}
""",
        None,
    ),
    "fillet, chamfer, shell": (
        BLOCK
        + """
  - {id: Hollow, op: shell, thickness: 2, remove: {of: Block, select: top}}
  - {id: Bevel, op: chamfer, distance: 1, distance2: 1, edges: {direction: z, near: [0, 0, 5]}}
  - {id: Round, op: fillet, radius: 1, edges: {direction: z, near: [80, 60, 5]}}
""",
        BOX - 76 * 56 * 8 - 5 - 10 * (1 - pi / 4),
    ),
    "rib": (
        """
  - {id: Angle_Sketch, op: sketch, plane: front, entities: [{type: polyline, points: [[0, 0], [40, 0], [40, 5], [5, 5], [5, 40], [0, 40]], closed: true}]}
  - {id: Angle, op: extrude, profile: Angle_Sketch, depth: 30}
  - {id: Middle, op: plane, base: front, offset: 15}
  - {id: Rib_Line, op: sketch, plane: Middle, entities: [{type: line, x1: 5, y1: 25, x2: 25, y2: 5}]}
  - {id: Web, op: rib, profile: Rib_Line, thickness: 4}
""",
        (40 * 5 + 35 * 5) * 30 + 20 * 20 / 2 * 4,
    ),
    "dimension, edit, look": (
        BLOCK
        + """
  - {id: Round, op: fillet, radius: 2, edges: {of: Block, direction: z, count: all}}
  - {id: Thicker, op: dimension, name: Length@Block, length: 20}
  - {id: Off, op: edit, action: suppress, feature: Round}
  - {id: Steel, op: material, material: Steel-S235JR}
  - {id: Paint, op: appearance, color: [40, 80, 120], transparency: 0.2}
""",
        2 * BOX,
    ),
    "edit: back on, rolled back": (
        BLOCK
        + """
  - {id: Notch_Sketch, op: sketch, on: {of: Block, select: top}, entities: [{type: rectangle, x1: 0, y1: 0, x2: 10, y2: 10}]}
  - {id: Notch, op: cut, profile: Notch_Sketch, through_all: true}
  - {id: Off, op: edit, action: suppress, feature: Notch}
  - {id: On, op: edit, action: unsuppress, feature: Notch, after: [Off]}
  - {id: Back, op: edit, action: rollback_to, feature: Notch, after: [On]}
  - {id: Ahead, op: edit, action: rollback_end, after: [Back]}
""",
        BOX - 1000,
    ),
    "edit: delete": (BLOCK + BORE + "  - {id: Gone, op: edit, action: delete, feature: Bore}\n", BOX),
    "planes": (
        BLOCK
        + BORE
        + """
  - {id: P_Offset, op: plane, type: offset, base: top, offset: 25}
  - {id: P_Angle, op: plane, type: angle, references: [{face: {of: Block, select: top}}, {edge: {of: Block, direction: x, near: [40, 0, 10]}}], angle: 30}
  - {id: P_Parallel, op: plane, type: parallel, references: [top, {vertex: [80, 60, 10]}]}
  - {id: P_Perpendicular, op: plane, type: perpendicular, references: [{edge: {of: Block, direction: x, near: [40, 0, 10]}}, {vertex: [0, 0, 10]}]}
  - {id: P_Curve, op: plane, type: normal_to_curve, references: [{edge: {of: Bore, type: circular, near: [40, 30, 10]}}, {vertex: [45, 30, 10]}]}
  - {id: P_Mid, op: plane, type: midplane, references: [{face: {of: Block, select: top}}, {face: {of: Block, select: bottom}}]}
  - {id: P_Three, op: plane, type: three_point, references: [{vertex: [0, 0, 0]}, {vertex: [80, 0, 0]}, {vertex: [80, 60, 10]}]}
  - {id: P_Tangent, op: plane, type: tangent, references: [{face: {of: Bore, type: cylindrical}}, right]}
  - {id: P_Same, op: plane, type: coincident, references: [{face: {of: Block, select: top}}]}
  - {id: P_Section, op: plane, type: live_section, references: [right]}
""",
        BOX - DISC,
    ),
    "axes and points": (
        BLOCK
        + BORE
        + """
  - {id: A_Planes, op: axis, type: two_planes, between: [front, right]}
  - {id: A_Edge, op: axis, type: edge, references: [{edge: {of: Block, direction: x, near: [40, 0, 10]}}]}
  - {id: A_Bore, op: axis, type: cylinder, references: [{face: {of: Bore, type: cylindrical}}]}
  - {id: A_Points, op: axis, type: two_points, references: [{vertex: [0, 0, 0]}, {vertex: [80, 60, 10]}]}
  - {id: A_Face, op: axis, type: point_face, references: [{vertex: [0, 0, 0]}, {face: {of: Block, select: top}}]}
  - {id: N_Vertex, op: point, type: vertex, at: [80, 60, 10]}
  - {id: N_Arc, op: point, type: arc_center, references: [{edge: {of: Bore, type: circular, near: [40, 30, 10]}}]}
  - {id: N_Face, op: point, type: face_center, references: [{face: {of: Block, select: right}}]}
  - {id: N_Edge, op: point, type: on_edge, references: [{edge: {of: Block, direction: x, near: [40, 0, 10]}}], percent: 25}
  - {id: N_Drop, op: point, type: projection, references: [{vertex: [0, 0, 0]}, {face: {of: Block, select: top}}]}
  - {id: N_Cross, op: point, type: intersection, references: [{edge: {of: Block, direction: x, near: [40, 0, 10]}}, right]}
  - {id: N_Free, op: point, type: coordinates, at: [1, 2, 3]}
  - {id: Frame_1, op: coordinate_system, at: [50, 0, 0], rotation: [0, 0, 90]}
  - {id: Frame_2, op: coordinate_system, origin: {vertex: [80, 60, 10]}, z_axis: {face: {of: Block, select: top}}}
""",
        BOX - DISC,
    ),
    "3D sketch": (
        """
  - id: Path
    op: sketch3d
    entities:
      - {type: line, start: [0, 0, 0], end: [10, 0, 0]}
      - {type: centerline, start: [0, 0, 0], end: [0, 0, 50]}
      - {type: point, at: [5, 5, 5]}
      - {type: arc, start: [20, 0, 0], mid: [25, 5, 0], end: [30, 0, 0]}
      - {type: spline, points: [[0, 0, 0], [5, 5, 5], [10, 0, 10]]}
      - {type: polyline, points: [[50, 0, 0], [90, 0, 0], [90, 40, 0], [90, 40, 40]], fillet: 5}
  - {id: Corner, op: sketch3d, entities: [{type: line, start: [0, 0, 0], end: [20, 0, 0]}, {type: line, start: [20, 0, 0], end: [20, 0, 20]}, {type: fillet, at: [20, 0, 0], radius: 4}]}
""",
        None,
    ),
    "curves": (
        """
  - {id: Ring, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 10}]}
  - {id: Coil, op: curve, type: helix, sketch: Ring, pitch: 5, revolutions: 4}
  - {id: Clock, op: curve, type: spiral, sketch: Ring, pitch: 3, revolutions: 3}
  - {id: Through, op: curve, type: xyz_points, points: [[0, 0, 0], [10, 5, 5], [20, 0, 10]]}
  - {id: N1, op: point, type: coordinates, at: [0, 0, 0]}
  - {id: N2, op: point, type: coordinates, at: [10, 10, 0]}
  - {id: N3, op: point, type: coordinates, at: [20, 0, 5]}
  - {id: Linked, op: curve, type: reference_points, through: [N1, N2, N3]}
  - {id: Bent, op: sketch, plane: top, entities: [{type: line, x1: 0, y1: 0, x2: 10, y2: 0}, {type: line, x1: 10, y1: 0, x2: 10, y2: 10}]}
  - {id: Joined, op: curve, type: composite, segments: [{of: Bent}]}
  - {id: Plan_Arc, op: sketch, plane: top, entities: [{type: arc, x1: 0, y1: 0, x2: 20, y2: 0, xm: 10, ym: 5}]}
  - {id: Side_Arc, op: sketch, plane: front, entities: [{type: arc, x1: 0, y1: 0, x2: 20, y2: 0, xm: 10, ym: 5}]}
  - {id: Both, op: curve, type: projected, kind: sketch_on_sketch, sketch: Plan_Arc, second_sketch: Side_Arc}
""",
        None,
    ),
    "curves on a part": (
        BLOCK
        + """
  - {id: Across, op: sketch, plane: top, entities: [{type: line, x1: 40, y1: -10, x2: 40, y2: 70}]}
  - {id: Dropped, op: curve, type: projected, kind: sketch_on_faces, sketch: Across, faces: {of: Block, select: top}}
  - {id: Split, op: curve, type: split_line, kind: projection, sketch: Across, faces: {of: Block, select: top}}
""",
        BOX,
    ),
    "split line by silhouette": (
        """
  - {id: Post, op: primitive, type: cylinder, radius: 5, height: 20}
  - {id: Split, op: curve, type: split_line, kind: silhouette, faces: {of: Post, type: cylindrical}, direction: right}
""",
        500 * pi,
    ),
    "surfaces from curves": (
        SHEET
        + """
  - {id: Arc_Line, op: sketch, plane: front, entities: [{type: line, x1: 10, y1: 0, x2: 10, y2: 20}, {type: centerline, x1: 0, y1: 0, x2: 0, y2: 20}]}
  - {id: Turned, op: surface, type: revolve, sketch: Arc_Line, angle: 180}
  - {id: Rail, op: sketch, plane: top, entities: [{type: line, x1: 100, y1: 0, x2: 100, y2: 40}]}
  - {id: Section, op: sketch, plane: front, entities: [{type: line, x1: 100, y1: 0, x2: 100, y2: 10}]}
  - {id: Swept, op: surface, type: sweep, profiles: [Section], path: Rail}
  - {id: High, op: plane, base: top, offset: 20}
  - {id: Low_Line, op: sketch, plane: top, entities: [{type: line, x1: 150, y1: 0, x2: 170, y2: 0}]}
  - {id: High_Line, op: sketch, plane: High, entities: [{type: line, x1: 150, y1: 5, x2: 170, y2: 5}]}
  - {id: Lofted, op: surface, type: loft, profiles: [Low_Line, High_Line]}
  - {id: Bounded, op: surface, type: boundary, profiles: [Low_Line, High_Line]}
  - {id: Square, op: sketch, plane: top, entities: [{type: rectangle, x1: 200, y1: 0, x2: 220, y2: 20}]}
  - {id: Flat, op: surface, type: planar, sketch: Square}
  - {id: Filled, op: surface, type: fill, segments: [{of: Square}]}
""",
        None,
    ),
    "surfaces from a part": (
        BLOCK
        + BORE
        + """
  - {id: Copy, op: surface, type: offset, faces: {of: Block, select: top}, distance: 5}
  - {id: Middle, op: surface, type: mid, faces: {of: Block, normal: z, count: all}}
  - {id: Unrolled, op: surface, type: flatten, faces: {of: Bore, type: cylindrical}}
  - {id: Ruled, op: surface, type: ruled, edges: {of: Block, direction: x, near: [40, 0, 10]}, distance: 8, ruled_kind: normal}
  - {id: Radiated, op: surface, type: radiate, edges: {of: Bore, type: circular, near: [40, 30, 10]}, plane: top, distance: 3}
""",
        BOX - DISC,
    ),
    "parting surface": (
        """
  - {id: Ball, op: primitive, type: sphere, radius: 10}
  - {id: Split, op: surface, type: parting, plane: top, bodies: {of: Ball}}
""",
        4000 / 3 * pi,
    ),
    "trim, untrim, extend": (
        SHEET
        + """
  - {id: Knife_Sketch, op: sketch, plane: front, entities: [{type: line, x1: 20, y1: -10, x2: 20, y2: 10}]}
  - {id: Knife, op: surface, type: extrude, sketch: Knife_Sketch, depth: 30}
  - {id: Trimmed, op: surface_edit, type: trim, tool: Knife, keep_faces: {near: [5, -15, 0]}}
  - {id: Longer, op: surface_edit, type: extend, edges: {of: Trimmed, near: [0, -15, 0]}, distance: 5}
""",
        None,
    ),
    "surface with a hole": (
        """
  - {id: Outline, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: 30, y2: 30}, {type: circle, cx: 15, cy: 15, radius: 5}]}
  - {id: Flat, op: surface, type: planar, sketch: Outline}
  - {id: Closed, op: surface_edit, type: delete_hole, edges: {of: Flat, type: circular}}
  - {id: Whole, op: surface_edit, type: untrim, faces: {of: Closed}}
""",
        None,
    ),
    "knit a box": (
        """
  - {id: Low, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: 20, y2: 10}]}
  - {id: High_Plane, op: plane, base: top, offset: 5}
  - {id: High, op: sketch, plane: High_Plane, entities: [{type: rectangle, x1: 0, y1: 0, x2: 20, y2: 10}]}
  - {id: Walls, op: surface, type: extrude, sketch: Low, depth: 5}
  - {id: Floor, op: surface, type: planar, sketch: Low}
  - {id: Lid, op: surface, type: planar, sketch: High}
  - {id: Box, op: surface_edit, type: knit, bodies: {type: sheet, count: all}, try_solid: true}
""",
        1000,
    ),
    "thicken": (SHEET + "  - {id: Wall, op: thicken, bodies: {of: Skin}, thickness: 2}\n", 40 * 30 * 2),
    "cut with a surface": (
        BLOCK
        + """
  - {id: Knife_Sketch, op: sketch, plane: front, entities: [{type: line, x1: 20, y1: -10, x2: 20, y2: 20}]}
  - {id: Knife, op: surface, type: extrude, sketch: Knife_Sketch, depth: 100, reverse: true}
  - {id: Halved, op: surface_edit, type: cut, tool: Knife}
""",
        None,
    ),
    "delete a face": (
        BLOCK
        + BORE
        + "  - {id: Healed, op: surface_edit, type: delete_face, faces: {of: Bore}, fill: true}\n",
        BOX,
    ),
    "replace a face": (
        BLOCK
        + """
  - {id: Slope_Sketch, op: sketch, plane: front, entities: [{type: line, x1: -10, y1: 15, x2: 90, y2: 15}]}
  - {id: Roof, op: surface, type: extrude, sketch: Slope_Sketch, depth: 100, both_directions: true}
  - {id: Raised, op: surface_edit, type: replace_face, faces: {of: Block, select: top}, replacement_faces: {of: Roof}}
""",
        BOX * 1.5,
    ),
    "primitives": (
        """
  - {id: Box, op: primitive, type: box, length: 10, width: 10, height: 10}
  - {id: Rod, op: primitive, type: cylinder, at: [50, 0, 0], radius: 5, height: 10, merge: false}
  - {id: Cone, op: primitive, type: cone, at: [100, 0, 0], radius: 6, top_radius: 3, height: 10, merge: false}
  - {id: Ball, op: primitive, type: sphere, at: [150, 0, 0], radius: 5, merge: false}
  - {id: Ring, op: primitive, type: torus, at: [200, 0, 0], radius: 10, tube_radius: 2, merge: false}
  - {id: Hexagon, op: primitive, type: prism, at: [250, 0, 0], radius: 5, sides: 6, height: 10, merge: false}
  - {id: Wedge, op: primitive, type: wedge, at: [300, 0, 0], length: 10, width: 10, height: 10, top_length: 10, top_width: 0, merge: false}
""",
        1000 + 250 * pi + 210 * pi + 500 / 3 * pi + 80 * pi * pi + 375 * sqrt(3) + 500,
    ),
    "boolean union": (
        BLOCK
        + """
  - {id: Post, op: primitive, type: box, at: [0, 0, 5], length: 10, width: 10, height: 10, merge: false}
  - {id: Join, op: boolean, type: union, target: {of: Block}, tools: {of: Post}}
""",
        BOX + 500,
    ),
    "boolean cut": (
        BLOCK
        + """
  - {id: Post, op: primitive, type: box, at: [0, 0, 5], length: 10, width: 10, height: 10, merge: false}
  - {id: Less, op: boolean, type: cut, target: {of: Block}, tools: {of: Post}}
""",
        BOX - 500,
    ),
    "boolean common": (
        BLOCK
        + """
  - {id: Post, op: primitive, type: box, at: [0, 0, 5], length: 10, width: 10, height: 10, merge: false}
  - {id: Shared, op: boolean, type: common, target: {of: Block}, tools: {of: Post}}
""",
        500,
    ),
    "draft angle": (
        BLOCK
        + "  - {id: Taper, op: draft_angle, faces: {of: Block, normal: +X}, angle: 5, neutral: {of: Block, select: bottom}}\n",
        BOX - 100 * tan(pi / 36) / 2 * 60,
    ),
    "text": (
        BLOCK + "  - {id: Label, op: text, text: AB1, on: {of: Block, select: top}, height: 8, depth: 0.5}\n",
        None,
    ),
    "gear": ("  - {id: Pinion, op: gear, teeth: 18, module: 2, width: 15, bore: 8}\n", None),
    "helical gear": ("  - {id: Pinion, op: gear, teeth: 20, module: 2, width: 15, helix_angle: 15}\n", None),
    "internal gear": ("  - {id: Ring, op: gear, teeth: 40, module: 1, width: 8, internal: true}\n", None),
    "sprocket": ("  - {id: Wheel, op: sprocket, teeth: 17, chain: ISO 606 08B, bore: 20}\n", None),
    "holes": (
        """
  - {id: Slab_Sketch, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: 300, y2: 100}]}
  - {id: Slab, op: extrude, profile: Slab_Sketch, depth: 30}
  - {id: H_Bore, op: hole_wizard, type: counterbore, on: {of: Slab, select: top}, at: [[20, 25, 30], [20, 75, 30]], fastener: SocketHeadCap, size: M6, end: through_all}
  - {id: H_Sink, op: hole_wizard, type: countersink, on: {of: Slab, select: top}, at: [[50, 25, 30]], fastener: SocketCTSKFlatHead, size: M6, end: through_all}
  - {id: H_Plain, op: hole_wizard, type: hole, on: {of: Slab, select: top}, at: [[80, 25, 30]], fastener: ScrewClearances, size: M8, end: through_all, fit: close}
  - {id: H_Tap, op: hole_wizard, type: tap, on: {of: Slab, select: top}, at: [[110, 25, 30]], fastener: TappedHole, size: M8, depth: 16}
  - {id: H_Pipe, op: hole_wizard, type: pipe_tap, on: {of: Slab, select: top}, at: [[140, 25, 30]], fastener: TaperedPipeTap, size: 1/4, depth: 15}
  - {id: H_Legacy, op: hole_wizard, type: legacy, on: {of: Slab, select: top}, at: [[170, 25, 30]], diameter: 7, depth: 12}
  - {id: S_Bore, op: hole_wizard, type: counterbore_slot, on: {of: Slab, select: top}, at: [[200, 25, 30]], fastener: SocketHeadCap, size: M6, end: through_all, slot_length: 10}
  - {id: S_Sink, op: hole_wizard, type: countersink_slot, on: {of: Slab, select: top}, at: [[230, 25, 30]], fastener: SocketCTSKFlatHead, size: M6, end: through_all, slot_length: 10}
  - {id: S_Plain, op: hole_wizard, type: hole_slot, on: {of: Slab, select: top}, at: [[260, 25, 30]], fastener: ScrewClearances, size: M6, end: through_all, slot_length: 10}
""",
        None,
    ),
    "advanced hole": (
        """
  - {id: Slab, op: primitive, type: box, length: 100, width: 40, height: 30}
  - {id: Stack, op: advanced_hole, on: {of: Slab, select: top}, at: [[20, 20, 30]], near: [{type: counterbore, size: M6, fastener: SocketHeadCap}, {type: straight, size: M6, end: through_all}], far: [{type: countersink, size: M6, fastener: SocketCTSKFlatHead}]}
  - {id: Tapped, op: advanced_hole, on: {of: Slab, select: top}, at: [[50, 20, 30]], near: [{type: straight, diameter: 12, depth: 5}, {type: straight_tap, size: M8, depth: 12}]}
  - {id: Pipe, op: advanced_hole, on: {of: Slab, select: top}, at: [[80, 20, 30]], near: [{type: taper_tap, size: 1/4, depth: 14}]}
""",
        None,
    ),
}

#: Two square tubes that cross at a corner, for the trims.
TUBES = """
  - {id: Rail_Path, op: sketch3d, entities: [{type: line, start: [0, 0, 0], end: [400, 0, 0]}]}
  - {id: Post_Path, op: sketch3d, entities: [{type: line, start: [0, 0, 0], end: [0, 0, 300]}]}
  - {id: Rail, op: structural_member, standard: iso, profile_type: square tube, size: 40x40x4, groups: [{segments: {of: Rail_Path, count: all}}]}
  - {id: Post, op: structural_member, standard: iso, profile_type: square tube, size: 40x40x4, groups: [{segments: {of: Post_Path, count: all}}]}
"""
for _kind in ("end_trim", "end_miter", "end_butt1", "end_butt2"):
    PART_CASES[f"weldment {_kind}"] = (
        TUBES
        + f"  - {{id: Trim, op: weldment_trim, type: {_kind}, bodies: {{of: Post}}, boundary: {{bodies: {{of: Rail}}}}}}\n",
        None,
    )
PART_CASES["frame corner"] = (
    TUBES
    + """
  - {id: Trim, op: weldment_trim, type: end_trim, bodies: {of: Post}, boundary: {bodies: {of: Rail}}}
  - {id: Cap, op: end_cap, faces: {of: Post, select: top}, thickness: 3}
  - {id: Plate, op: gusset, faces: [{of: Rail, select: top}, {of: Post, normal: +X}], d1: 40, d2: 40, thickness: 5}
  - {id: Bead, op: weld_bead, faces: {of: Plate, normal: y, count: all}, second_faces: {of: Rail, select: top}, size: 3, sides: both}
""",
    None,
)

FOLDED = """
  - {id: Blank, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: 100, y2: 60}]}
  - {id: Sheet, op: base_flange, profile: Blank, thickness: 2, bend_radius: 2}
"""
#: These need the SheetMetal add-on.
SHEET_CASES: dict[str, str] = {
    "edge flange, unfold, fold": FOLDED
    + """
  - {id: Wall, op: edge_flange, edge: {of: Sheet, direction: y, near: [100, 30, 2]}, length: 20}
  - {id: Flat, op: sheet_metal, type: flat_pattern}
  - {id: Bent, op: sheet_metal, type: fold}
""",
    "miter flange": FOLDED
    + """
  - {id: Section, op: sketch, plane: right, entities: [{type: line, x1: 0, y1: 2, x2: 0, y2: 17}]}
  - {id: Lip, op: sheet_metal, type: miter_flange, profile: Section, edges: {of: Sheet, direction: x, near: [50, 0, 2]}}
""",
    "swept flange": FOLDED
    + """
  - {id: Section, op: sketch, plane: right, entities: [{type: line, x1: 0, y1: 2, x2: 0, y2: 17}]}
  - {id: Lip, op: sheet_metal, type: swept_flange, profile: Section, edges: {of: Sheet, direction: x, near: [50, 0, 2]}}
""",
    "sketched bend": FOLDED
    + """
  - {id: Bend_Line, op: sketch, on: {of: Sheet, select: top}, entities: [{type: line, x1: 60, y1: 0, x2: 60, y2: 60}]}
  - {id: Bend, op: sheet_metal, type: sketched_bend, profile: Bend_Line, fixed_face: {of: Sheet, select: top}, angle: 90}
""",
}
for _kind, _extra in {
    "open": "length: 6, gap: 1",
    "closed": "length: 6",
    "tear_drop": "angle: 220, radius: 2",
    "rolled": "angle: 270, radius: 3",
    "double": "length: 12, gap: 1",
}.items():
    SHEET_CASES[f"hem {_kind}"] = (
        FOLDED
        + f"  - {{id: Edge, op: hem, type: {_kind}, edges: {{of: Sheet, direction: y, near: [100, 30, 2]}}, {_extra}}}\n"
    )

#: Two blocks and a pin. Each mate: its fields, and where the moving part's origin must end up.
MATE_CASES: dict[str, str] = {
    "coincident": "alignment: anti_aligned, entities: [{of: Pin, select: bottom}, {of: Base, select: top}]",
    "concentric": "entities: [{of: Pin, type: cylindrical}, {of: Base, type: cylindrical}]",
    "parallel": "entities: [{of: Pin, select: bottom}, {of: Base, select: right}]",
    "perpendicular": "entities: [{of: Pin, select: bottom}, {of: Base, select: top}]",
    "tangent": "entities: [{of: Pin, type: cylindrical}, {of: Base, select: top}]",
    "distance": "distance: 12, entities: [{of: Pin, select: bottom}, {of: Base, select: top}]",
    "angle": "angle: 30, entities: [{of: Pin, select: bottom}, {of: Base, select: top}]",
    "lock": "entities: [{of: Pin, select: bottom}, {of: Base, select: top}]",
    "symmetric": "options: {plane: right}, entities: [{of: Other, select: right}, {of: Base, select: right}]",
    "width": "entities: [{of: Base, select: left}, {of: Base, select: right}, {of: Other, select: left}, {of: Other, select: right}]",
    "gear": "options: {ratio_numerator: 1, ratio_denominator: 2}, entities: [{of: Pin, type: cylindrical}, {of: Pin_2, type: cylindrical}]",
    "cam": "entities: [{of: Pin, type: cylindrical}, {of: Other, select: bottom}]",
    "slot": "entities: [{of: Pin, type: cylindrical}, {of: Slotted, type: cylindrical, near: [10, 15, 5]}]",
    "hinge": "entities: [{of: Pin, type: cylindrical}, {of: Base, type: cylindrical}, {of: Pin, select: bottom}, {of: Base, select: top}]",
    "rack_pinion": "options: {pitch_diameter: 10}, entities: [{of: Other, kind: edge, direction: x, near: [10, 0, 0]}, {of: Pin, type: cylindrical}]",
    "screw": "options: {revolution_value: 2}, entities: [{of: Pin, type: cylindrical}, {of: Base, type: cylindrical}]",
    "universal_joint": "entities: [{of: Pin, type: cylindrical}, {of: Pin_2, type: cylindrical}]",
    "profile_center": "entities: [{of: Pin, select: bottom}, {of: Base, select: top}]",
    "linear_coupler": "options: {ratio_numerator: 1, ratio_denominator: 2}, entities: [{of: Other, select: right}, {of: Third, select: right}]",
}

#: Variants FreeCAD cannot do; the op says so (``UNSUPPORTED_CAPABILITY``).
REFUSED = {
    "surface.freeform": SHEET + "  - {id: Push, op: surface, type: freeform, faces: {of: Skin}}\n",
}

#: Ops whose live test needs files, a drawing or an add-on's library.
ELSEWHERE = {
    "component", "fastener", "mate", "explode", "configuration", "body_as_part", "sheet", "view", "annotate", "table",
    "properties", "save", "export", "render", "scene", "decal", "macro", "mesh", "fem", "cam", "surface.from_mesh",
    "sheet_metal.tab_and_slot", "sheet_metal.forming_tool", "curve.split_line.intersection",
    "addin",  # downloads third-party code, so it is run by hand
}  # fmt: skip
