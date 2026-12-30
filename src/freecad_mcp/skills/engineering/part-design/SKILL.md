---
name: part-design
description: Design and modify FreeCAD parts from engineering requirements in one CAD plan, as a design engineer does - sketches, features, standard holes, patterns, gears, reference geometry, curves, surfaces, sheet metal, materials, parameters, configurations and verified saves. Use for any part modeling or part change.
---

# Part design

## Routing (strict, in this order)

1. **`execute_cad_plan`**: the whole part (or a family of parts) in one plan.
2. **`run_batch`**: reads such as `analyze_model` feature listings and `get_view`, chained in one call.
3. **A single typed tool**: one isolated query or tweak, such as `parameters` to resize.
4. **`execute_python`, last resort**: an API gap no op reaches. State the gap first.

Plan syntax, projects and generators are covered by the `cad-plans` skill
(`get_skill("cad-plans")`). Op fields: `describe_cad_ops(ops=[...])`.

## Before writing the plan

Confirm what the request leaves open, and never invent it:

* governing dimensions and units, material, and any tolerance that drives geometry;
* new part or the active one (`document.mode`);
* where files go: an existing project folder (its naming is followed) or a new one.

Put every driving value in `parameters`. They become the model's spreadsheet, so a revision is
one `parameters(action="set", ...)` call.

## Build order that rebuilds reliably

1. Base sketch on a standard plane: `top` (XY) for plates and blocks, `front` (XZ) or
   `right` (YZ) for profiles. Add `constraints` and `dimensions` when the design intent matters.
2. Base feature: `extrude`, `revolve`, `sweep` or `loft`. A plain box or cylinder boss is one
   `primitive`.
3. Secondary features on faces chosen by selectors: `{of: Base_Plate, select: top}`.
   Never use guessed numbers.
4. Holes: `hole_wizard` for anything that takes a fastener or a tap (clearance, counterbore,
   countersink, tapped, slots; every position in one op's `at`), with standard, fastener
   type and size from `browse_hole_standards`. Plain `hole` only for a non-standard bore.
   `pattern` (linear, circular or mirror) for repeated features.
5. Fillets and chamfers last, so edge selections stay stable.
6. `shell`, `material`, `appearance`, `properties`.

An outline must be closed, without loose lines or the same line twice. Outlines that overlap are
joined, with a warning; outlines that only share an edge are refused.

## Example: a bracket in one call

```yaml
document: {type: part, mode: new, name: Motor_Bracket}
units: mm
parameters: {width: 100, depth: 60, t: 6}
features:
  - id: Bracket_Sketch
    op: sketch
    plane: top
    entities: [{type: rectangle, x1: 0, y1: 0, x2: $width, y2: $depth}]
  - {id: Bracket_Plate, op: extrude, profile: Bracket_Sketch, depth: $t}
  - {id: Mount_Holes, op: hole_wizard, type: hole, on: {of: Bracket_Plate, select: top}, at: [[10, 10, $t], [50, 10, $t], [90, 10, $t]], standard: ISO, fastener: ScrewClearances, size: M6, fit: normal, end: through_all}
  - {id: Bracket_Fillets, op: fillet, radius: 4, edges: {of: Bracket_Plate, type: straight, direction: z, count: all}}
  - {id: Bracket_Material, op: material, material: AlMg3F24}
  - {id: Bracket_Properties, op: properties, properties: {Description: Motor bracket}}
verification: {rebuild: true, expect: {bodies: 1}}
```

For several related parts, or a part with its drawing, write a **project**
(`documents:`) instead. Files are then saved as `<CODE>-P0001_<Name>.FCStd` in
`01_Parts/`, or in the existing folder's convention.

## Editing an existing part

* Read first, in one `run_batch`: `analyze_model(analysis_type="features")` (tree and
  dimension names), `analyze_model(analysis_type="summary")` and one `get_view`.
* Only sizes change? `parameters(action="set", values={...})`, or a `dimension` op
  (`name: "Length@Base_Plate"`) for a value that is not a parameter.
* Otherwise one plan with `document: {mode: active}`: `edit` to suppress, unsuppress or delete a
  feature, `configuration` to switch, and new features that reference existing ones by tree name.
* `review_comments(action="list")` shows what the user pinned to faces in FreeCAD. Do the work,
  then resolve each comment with a reply.
* `history(action="undo")` takes back the last step, one undo per plan step.

## Sheet metal

Needs the `sheetmetal` add-on. Start with `base_flange` (thickness, bend radius, K-factor), then
`edge_flange`, `hem` and `sheet_metal` (miter flange, sketched bend, fold, flat pattern ...). See
`get_skill("cad-plans", file="references/sheet-metal-ops.md")`. In a project, set
`kind: sheet_metal` so the file goes to `04_Sheet_Metal/` with the `SM` code. Exporting the part
as `DXF` writes its flat pattern.

## Curves

One op, `curve`, with a `type` (fields: `references/curve-ops.md` of `cad-plans`):

* **Springs and threads:** `type: helix` from a circle `sketch` plus two of `pitch`,
  `height`, `revolutions`, then a `sweep` of a small circle along it (`path: <curve id>`).
* **Splitting a face** (for a paint boundary or a draft): `split_line` (`kind: projection`
  with a `sketch` and `faces`).
* **A sweep path from several sketch segments or edges:** `composite` with
  `segments: [{of: Path_Sketch}]`.

```yaml
document: {type: part, mode: new, name: Spring}
units: mm
features:
  - {id: Coil_Base, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 20}]}
  - {id: Coil_Helix, op: curve, type: helix, sketch: Coil_Base, pitch: 8, revolutions: 10}
  - {id: Wire_Sketch, op: sketch, plane: front, entities: [{type: circle, cx: 20, cy: 0, radius: 1.5}]}
  - {id: Coil, op: sweep, profile: Wire_Sketch, path: Coil_Helix}
```

## Surfaces

For shapes a solid feature cannot make (a skin, a blend, a trimmed patch), model surfaces, then
turn them into a solid. Fields: `references/surface-ops.md` of `cad-plans`.

* `surface` with a `type`: `extrude`, `revolve`, `sweep`, `loft`, `boundary`, `fill`, `planar`,
  `offset`, `ruled`, `radiate`, `mid`, `flatten`, `parting`, `from_mesh`. A sweep `path` or a
  boundary profile may be a `curve` id. Freeform sculpting is not available in FreeCAD.
* `surface_edit` with a `type`: `knit` (sew sheet `bodies`), `trim`, `untrim`, `extend`,
  `delete_face`, `replace_face`, `delete_hole`, `cut` (cut a solid with a surface).
* `thicken` makes the sheet body a solid (`side`, or `cut: true`), or use `fill_volume` on a closed
  knit body. Pick sheet bodies with `bodies: {type: sheet, count: all}`.

```yaml
document: {type: part, mode: new, name: Skin_Panel}
units: mm
features:
  - {id: Skin_Profile, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 30}]}
  - {id: Skin, op: surface, type: extrude, sketch: Skin_Profile, depth: 40}
  - {id: Skin_Solid, op: thicken, bodies: {of: Skin, type: sheet}, thickness: 2, side: side1}
```

## After the run

* `status: done` comes with `verify` (bodies, volume); report it with the saved path.
* `status: partial`: use `error.suggestion` and `also_failing`, then resume with
  `resume_from=<execution_id>`.
* Selector errors list the candidates. Narrow with `near`, `type` or `radius`.

## Hand-offs

Frames from tube or angle: `weldment-frames`. Assemblies: `assembly-integration`. Drawings:
`drawing-release`. Strength: `simulation-fem`. G-code: `cam-manufacturing`. A DFM check:
`manufacturing-review`. Acceptance against criteria: `quality-validation`.

## Last resort

`execute_python` only for an API operation no op or tool reaches; name the gap, keep the
script to it and report what changed. No checkpoint or resume.
