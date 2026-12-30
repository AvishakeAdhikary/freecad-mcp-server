---
name: weldment-frames
description: Build welded frames in FreeCAD in one CAD plan - steel profiles (square tube, pipe, angle, channel, beams) along 3D sketch paths with mitre or butt corners, trims, end caps, gussets, weld beads and the cut list on a drawing. Use for frames, racks, stands, guards and any structural-member design.
---

# Weldment frames

## Routing (strict, in this order)

1. **`execute_cad_plan`**: the frame (path sketches, structural members, trims, end caps,
   gussets, welds) and, in a project, its drawing with the cut list, in one call.
2. **`run_batch`**: `browse_weldment_profiles` for the profile words, and reads such as
   `analyze_model` bodies and `get_view`, chained in one call.
3. **A single typed tool**: one isolated query or tweak only.
4. **`execute_python`, last resort**: a gap no op reaches. State the gap first.

Plan syntax and projects are in the `cad-plans` skill. Op fields:
`describe_cad_ops(ops=["structural_member", "weldment_trim", "end_cap", "gusset", "weld_bead"])`
or `get_skill("cad-plans", file="references/weldment-ops.md")`.

## Confirm before building

Ask for what is missing; never invent it:

* overall size (length, width, height) and the load or use, so the profile is the user's choice;
* profile: standard, type and size, and the material;
* corner style (mitre or butt), end treatment (open, capped) and which joints get gussets;
* weld size and whether welds are continuous or intermittent;
* drawing: sheet size, scale, views, and whether a cut list is needed.

## Workflow

1. **Profiles.** `browse_weldment_profiles()` for the standards (`iso`, `ansi`, `bs`, `is`), then
   with `standard`, then with `profile_type` for the sizes, all in one `run_batch`. Everyday words
   work (`square tube`, `pipe`, `angle`, `channel`, `i beam`), and tubes, pipes and angles
   take any size written as dimensions, e.g. `40x40x4` or `48.3x3.2`.
2. **Layout.** One `sketch3d` per group of members that share a corner treatment (a closed
   `polyline` for a mitred rectangle, `line` entities for legs), or a `sketch` on a plane.
   Z is up. Dimensions come from `parameters`.
3. **Members.** `structural_member` with `standard`, `profile_type`, `size` and `groups`.
4. **Trim.** `weldment_trim` where members overlap (`end_trim` against a boundary,
   or `end_miter` / `end_butt1` / `end_butt2` between two members).
5. **Ends and corners.** `end_cap` on the end faces, `gusset` between two faces.
6. **Welds.** `weld_bead` between two face sets, or along edges.
7. **Drawing.** `sheet`, `view` ops, then a `table` of `type: weldment_cut_list`.

## Example: a table frame and its cut list

```yaml
project: {name: Table Frame, code: TBL, revision: A}
units: mm
parameters: {w: 800, d: 600, h: 700}
documents:
  - id: frame
    name: Table Frame
    kind: weldment
    exports: [STEP]
    plan:
      features:
        - {id: Top_Path, op: sketch3d, entities: [{type: polyline, closed: true, points: [[0, 0, $h], [$w, 0, $h], [$w, $d, $h], [0, $d, $h]]}]}
        - id: Leg_Path
          op: sketch3d
          entities:
            - {type: line, start: [0, 0, 0], end: [0, 0, $h]}
            - {type: line, start: [$w, 0, 0], end: [$w, 0, $h]}
            - {type: line, start: [$w, $d, 0], end: [$w, $d, $h]}
            - {type: line, start: [0, $d, 0], end: [0, $d, $h]}
        - id: Top_Rails
          op: structural_member
          standard: iso
          profile_type: square tube
          size: 40x40x4
          groups:
            - {segments: {of: Top_Path}, corner_treatment: end_miter}
        - id: Legs
          op: structural_member
          standard: iso
          profile_type: square tube
          size: 40x40x4
          groups:
            - {segments: {of: Leg_Path}}
        - {id: Trim_Legs, op: weldment_trim, type: end_trim, bodies: {of: Legs, count: all}, boundary: {bodies: {of: Top_Rails, count: all}}}
        - {id: Foot_Caps, op: end_cap, faces: {of: Legs, select: bottom, count: all}, thickness: 3, offset: 0}
        - {id: Corner_Gusset, op: gusset, faces: [{of: Legs, normal: +X, near: [20, 0, 600]}, {of: Top_Rails, normal: -Z, near: [100, 0, $h - 20]}], d1: 60, d2: 60, thickness: 5}
        - {id: Gusset_Weld, op: weld_bead, faces: {of: Top_Rails, normal: -Z, near: [50, 0, $h - 20]}, second_faces: {of: Corner_Gusset, normal: -Y}, size: 4}
  - id: frame_drawing
    drawing_of: frame
    exports: [PDF]
    sheet: {size: A3, scale: [1, 10]}
    plan:
      features:
        - {id: Iso_View, op: view, view: isometric, position: [200, 150], scale: 0.1}
        - {id: Front_View, op: view, view: front, position: [100, 90], scale: 0.1}
        - {id: Cut_List, op: table, type: weldment_cut_list, view: Iso_View, anchor: top_right}
```

## Groups, corners and trims

* A `structural_member` takes one or more `groups`. Each group's `segments` selector names the
  sketch (`of: <sketch id>`); with no `count` it takes every segment of that sketch. Narrow it
  with `direction: z`, `near: [x, y, z]` or `index`. Segments of one group that meet at a
  vertex get its `corner_treatment`: `end_miter`, `end_butt1`, `end_butt2` or `none`.
* A group may override `rotation` (degrees about the path), `mirror` (`horizontal` or
  `vertical`), `gap` (needs a corner treatment) and `merge_miter` (mitre only).
* Members in different groups, or in different `structural_member` features, do not join
  automatically: use `weldment_trim`. Every trim type needs a `boundary`:
  `{bodies: <selector>}` or `{faces: <selector>}`. Pick members with
  `bodies: {of: <structural_member id>, count: all}`.
* `profile_file: "C:/profiles/tube.FCStd"` replaces standard, profile_type and size with the
  sketch in that file. `transfer_material: true` gives the members the profile's material.

## End caps, gussets and welds

* `end_cap`: `faces` (the end faces; `count: all`), `thickness`, `direction`
  (`outward` or `inward`), `offset` (inset from the outer edges) or `inset_ratio`, and
  `corner: chamfer|fillet` with `corner_size`.
* `gusset`: two flat faces, as a list of two selectors or one selector with `count: 2`.
  `profile: triangular` takes `d1`, `d2`; `polygonal` adds `d3` or `angle`. `thickness`,
  `side` (`left`, `both`, `right`), `location` (`mid_point`, `start`, `end`), `offset` and
  `chamfer` are optional.
* `weld_bead`: `faces` with `second_faces`, or `edges`; `size`; `sides: selected|both`;
  `intermittent: {length, pitch}` for a stitch weld on straight edges (pitch is centre to centre).
* Selectors pick faces by meaning: `select: top`, `normal: +X`, `near: [x, y, z]`. Name the
  feature the face belongs to in `of` (a gusset's own faces are `of: <gusset id>`).

## Cut list on the drawing

`table` with `type: weldment_cut_list` groups the members by profile and length, with item
numbers and quantities. Its `view` is a `view` op's id, so it runs after the view.

## After the run

* `status: done` comes with `verify`; report the saved paths and the body count, and look at one
  `get_view`.
* `status: partial`: fix the failed step, then resume with `resume_from=<execution_id>`.
  Selector errors list candidates; narrow with `near`, `normal` or `direction`.
* Report what was not supplied or checked: structural capacity, weld procedure and
  inspection class, tolerances. A rebuilt frame is not an engineering approval.

## Hand-offs

Stress and deflection: `simulation-fem`. Mounting the frame in a machine:
`assembly-integration`. The drawing beyond the example: `drawing-release`.

## Last resort

`execute_python` only for a gap no op reaches; name the gap first and report exactly what
ran. It has no checkpoint or resume.
