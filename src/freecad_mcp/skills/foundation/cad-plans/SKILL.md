---
name: cad-plans
description: Build or change FreeCAD parts, assemblies and drawings in one call with YAML CAD plans and multi-document projects (generators, @doc references, industry naming, geometry checks, resume, run_batch, memory). Use first for any FreeCAD modeling or multi-step CAD task.
---

# CAD plans

One `execute_cad_plan` call replaces dozens of tool calls: it validates the whole job
before touching FreeCAD, builds it, names and saves files to an industry layout,
checkpoints every step and resumes after a failure.

## Routing (strict, in this order)

1. **`execute_cad_plan`** for every creation or modification: one plan for one
   document, one *project* for several parts, assemblies and drawings.
2. **`run_batch`** for reads, pictures, analysis or chained typed calls. One round trip
   for the whole chain.
3. **A single typed tool** only for one isolated query or tweak.
4. **`execute_python`, last resort.** Only for a FreeCAD API gap that 1-3 cannot reach.
   Name the gap to the user first. Never use it for modeling the plan language covers.

## Workflow

1. Get missing requirements from the user (dimensions, units, material, output folder,
   revision); never invent them. Put the values in `parameters`.
2. Unsure of an op's fields? Call `describe_cad_ops(ops=[...])` **once** for every op you
   need, or read `references/<group>-ops.md` via `get_skill("cad-plans", file=...)`.
3. Write the **whole** job as one plan or project. If the user has a workspace, save
   it as a `.yaml` file and pass the path, so it can be reviewed, versioned and reused.
4. Call `execute_cad_plan(plan)` directly. Impossible geometry (open outlines, an axis
   through its profile, zero sizes) is refused before anything is built.
5. On `status: partial`, one answer holds the failing step, a tested `suggestion` where one
   exists, and `also_failing`: other steps that would fail. Fix them all, then
   `execute_cad_plan(plan, resume_from=<execution_id or prj-... id>)`. Never rerun from
   scratch: completed steps are already in the model.
6. Look at the result once: `get_view(view="standard")`.

`inspect_cad_plan(plan, geometry=true)` rehearses a plan in a hidden document and discards it.
Use it only when building for real would be a problem, e.g. in a file the user is working on.

## A plan (one document)

```yaml
document: {type: part, mode: new}        # part | assembly | drawing; mode new | active
units: mm                                # every unsuffixed number; angles are degrees
parameters: {width: 80, depth: 60, t: 8}
features:
  - id: Base_Sketch
    op: sketch
    plane: top                           # top = XY, front = XZ, right = YZ
    entities: [{type: rectangle, x1: 0, y1: 0, x2: $width, y2: $depth}]
  - {id: Base_Plate, op: extrude, profile: Base_Sketch, depth: $t}
  - {id: Mount_Hole, op: hole, on: {of: Base_Plate, select: top}, at: [10, 10, $t], diameter: 6.6, through_all: true}
  - {id: Mount_Hole_Pattern, op: pattern, type: linear, features: [Mount_Hole], direction: X, count: 3, spacing: 30}
  - {id: Edge_Fillets, op: fillet, radius: 3, edges: {of: Base_Plate, type: straight, direction: z, count: all}}
verification: {rebuild: true, expect: {bodies: 1}}
```

* Expressions: `$width / 2 + 1`, unit suffixes `"5in"`. `after: [ids]` forces order.
* Outlines: `{type: polyline, points: [[0, 0], [40, 0], [40, 5]], closed: true}` beats single lines.
* `parameters` become the model's spreadsheet and stay linked: later,
  `parameters(action="set", values={"width": 100})` resizes the part without a new plan.
* Z is up. `top` is +Z, `front` is -Y, `right` is +X. A `front` sketch extrudes towards -Y.

## Op index

Fields come from `describe_cad_ops(ops=[...])` (one call for all the ops you need) or the
reference file, read with `get_skill("cad-plans", file="references/<file>")`.

| Job | Ops | Reference | Look names up first |
|---|---|---|---|
| Solid features | sketch, extrude, cut, revolve, sweep, loft, rib, hole, fillet, chamfer, shell, pattern, dimension, edit, configuration, material, appearance, body_as_part | part-ops.md | |
| Shapes without a sketch | primitive, boolean, draft_angle, text, gear, sprocket, mesh | shape-ops.md | |
| Standard holes | hole_wizard, advanced_hole | hole-ops.md | `browse_hole_standards` |
| Reference geometry, 3D paths | plane, axis, point, coordinate_system, sketch3d | reference-ops.md | |
| Curves (helix, split line, composite path ...) | curve | curve-ops.md | |
| Surfaces | surface, surface_edit, thicken | surface-ops.md | |
| Sheet metal | base_flange, edge_flange, hem, sheet_metal | sheet-metal-ops.md | |
| Welded frames | structural_member, weldment_trim, end_cap, gusset, weld_bead | weldment-ops.md | `browse_weldment_profiles` |
| Assemblies | component, fastener, mate, explode | assembly-ops.md | `browse_fasteners`, `browse_parts_library` |
| Drawings | sheet, view, annotate, table | drawing-ops.md | `list_drawing_resources` |
| Simulation, machining | fem, cam | study-ops.md | |
| Properties, output, automation | properties, save, export, render, scene, decal, macro, addin | output-ops.md | |

* **Never model a standard part.** Bolts, screws, nuts, washers and pins are `fastener` ops;
  standard holes are `hole_wizard`; frame members are structural profiles.
* **Never guess a catalog string.** `standard`, `size`, `profile_type`, `format` and
  `template` values come from the tools above, all levels in one `run_batch`.
* Sheet metal and fasteners need free FreeCAD add-ons. `REQUIRES_ADDON` says which: ask the
  user, then `add_addin(...)`. It works without a restart.

## A project (several documents, one call)

```yaml
project: {name: Gearbox, code: GBX, revision: A}
units: mm
parameters: {wall: 4}                        # inherited; a document's own parameters win
output_dir: C:/Work/Gearbox                  # omit: next to the plan file
documents:
  - {id: housing, name: Housing, plan_file: housing.yaml, exports: [STEP]}
  - id: shaft
    name: "Shaft {length}"
    for_each: {as: length, values: [100, 150]}   # a family: shaft_100, shaft_150
    plan: {features: [...uses $length...]}
  - id: gearbox
    type: assembly
    name: Gearbox
    plan: {features: [{id: Housing_1, op: component, file: "@housing", fixed: true}]}
  - id: gearbox_drawing
    drawing_of: gearbox                        # same number as its model
    exports: [PDF]
    plan: {features: [{id: Front_View, op: view, view: front, position: [120, 150]}]}
```

* `"@<doc id>"` becomes that document's saved path and orders the documents.
* Every document is validated before anything runs; all problems come back together.
* Each document is saved, gets `PartNo`/`Description`/`Revision` properties, is exported,
  then **closed** (unless `keep_open` or last) to keep memory free.
* Document entry keys: `id`, `name`, `type`, `kind` (part/sheet_metal/weldment/purchased),
  `plan` or `plan_file`, `parameters`, `save` (explicit path), `number`, `drawing_of`,
  `sheet` (a drawing's `sheet` op fields), `properties`, `exports`, `keep_open`, `after`, `for_each`.

## Generators (no copy-paste features)

```yaml
- repeat: {count: 4, as: i, start: 1}           # or for_each: {as: d, values: [6, 8]}
  features:
    - {id: "Rib_{i}_Sketch", op: sketch, plane: right, entities: [...uses $i...]}
    - {id: "Rib_{i}", op: rib, profile: "Rib_{i}_Sketch", thickness: 3}
```

Prefer a `pattern` op when the copies are geometric repeats; use generators when each
copy differs (sizes, positions computed from `$i`).

## Naming and folders (default, industry practice)

* **Feature ids are descriptive PascalCase_With_Underscores** (`Base_Plate`, `Front_View`);
  they become tree names. Generic ids such as `s1` or `f2` are accepted but flagged.
* **Adapt first.** If `output_dir` already holds FreeCAD files, the project follows
  their folders, file-name pattern and next free number (`layout.source: detected`).
* **Otherwise a standard tree:** `<CODE>_<Name>/01_Parts, 02_Assemblies, 03_Drawings,
  04_Sheet_Metal, 05_Exports/<FMT>, 06_Renders, 07_Plans`. Files are named
  `<CODE>-<TYPE><NNNN>_<Description>.FCStd` (P part, A assembly, SM sheet metal, W weldment,
  PB purchased), and each type has its own counter. The revision is a property, and exports
  add `_Rev<X>`. Only pass `save:` paths or `layout: flat` when the user asks for them.

## Selectors

Faces and edges are chosen by meaning: `{of: Base_Plate, select: top}`,
`{of: Base_Plate, type: circular, radius: 3, count: all}`. Full table:
`get_skill("cad-plans", file="references/selectors.md")`. Mates take the same selectors, so an
assembly needs no lookup first. A selector failure lists the candidates; narrow it with
`near`, `type` or `radius`.

## run_batch (reads and leftovers)

```json
[{"id": "mass", "tool": "analyze_model", "args": {"analysis_type": "mass_properties"}},
 {"tool": "get_view", "args": {"view": "isometric", "labels": "faces"}},
 {"tool": "compare_documents", "args": {"document_a": "C:/RevA/Housing.FCStd", "document_b": "Housing"}}]
```

`{"$ref": "mass.data.<key>"}` as an argument takes the value from an earlier call's result.

## Memory and shared sessions

* The server closes idle, **saved** documents when RAM is low. Unsaved ones come back
  in `state.memory.needs_confirmation`: ask the user, then call
  `manage_memory(action="release", save=[approved titles])`.
* Plans run one at a time per server. Other agents' recently used documents are never closed.

## Last resort

`execute_python` only for an API call no op or tool reaches; state the gap first. It runs
arbitrary code inside FreeCAD with no validation, checkpoint or resume. Keep it to the gap
and report exactly what it changed.
