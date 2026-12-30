# CAD plans (YAML)

A CAD plan describes a part, an assembly or a drawing as a list of features in YAML or JSON. A
**project** groups several plans into one. The server checks everything, then builds it in one tool
call.

| Tool | Touches FreeCAD? | Purpose |
|---|---|---|
| `execute_cad_plan(plan, dry_run, verify, resume_from, verbose)` | unless `dry_run` | Builds the model, or every document of a project, then verifies it. |
| `inspect_cad_plan(plan, verbose, geometry)` | only with `geometry` | Checks the plan and returns order and warnings. `geometry=true` also builds it in a hidden document and throws that away. |
| `describe_cad_ops(ops)` | never | Every op with a summary; with names, the fields and an example. |

`plan` may be YAML or JSON text, an object, or the **path** of a `.yaml`, `.yml` or `.json` file.

## Pipeline

```
YAML ─ parser ─ generators ─ schema ─ normalizer ─ planner ─ geometry ─ compiler ─ runner ─ verifier
                             (extra    (params,     (order,   checks     (fixed     (one bridge call
                              keys      units,       cycles)  (static)    table)     per step,
                              refused)  selectors)                                   checkpoints)
```

* **parser**: a safe YAML loader. Anchors and aliases are refused, and input is capped at 256 KB.
* **expressions**: `$param`, `+ - * / ** %`, `min max abs sqrt round`, and unit suffixes such as
  `"0.5in"` and `"30deg"`. There is no `eval`.
* **normalizer**: lengths become millimetres, FreeCAD's own unit; angles stay in degrees.
* **planner**: orders steps by what they refer to, and reports duplicates, unknown ids and cycles.
* **compiler**: each op becomes calls into a fixed table. No code is generated.

## Geometry checks

1. **Before building, always.** Mistakes the numbers alone prove: an outline that is open or crosses
   itself, a zero size, a revolve axis through its profile. FreeCAD is not needed. Only certain
   mistakes are refused.
2. **On request.** `inspect_cad_plan(plan, geometry=true)` rehearses the plan in a hidden document with
   the same code as the real build. It reports volume, bodies and every failing step. Library
   fasteners are not rehearsed.
3. **After a failure, automatically.** The same answer that reports the failed step also holds:
   * `suggestion`: a value that was tried and works, such as the largest fillet radius;
   * `also_failing`: later steps that would fail too.

   Suggestions are never applied by themselves. The scan has a 20 s budget.

A build that succeeds makes no extra calls to FreeCAD.

## Plan structure

```yaml
document: {type: part, mode: new}           # type: part | assembly | drawing; mode: new | active
units: mm                                   # for every number without a suffix
parameters: {width: 80, thickness: "5mm"}
features:
  - {id: Base_Sketch, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: $width, y2: 60}]}
  - {id: Base, op: extrude, profile: Base_Sketch, depth: $thickness}
verification: {rebuild: true, expect: {bodies: 1, volume: {value: 24000, tolerance: 0.01}, max_errors: 0}}
execution: {stop_on_error: true, name_features: true, rebuild_each: false}
```

* `document` and `version` are optional. A plan without `document` makes a new part.
* `after: [ids]` forces an order that the references do not imply.
* **Parameters stay live.** They become a spreadsheet in the model, and dimensions written with `$`
  stay linked to it: `parameters(action="set", values={"width": 100})` resizes the part later. Raw
  spline and polyline points are fixed numbers.

## Ops

`describe_cad_ops(ops=[...])` gives the fields. The same reference is in the
[cad-plans skill](../src/freecad_mcp/skills/foundation/cad-plans/references/).

| Group | Ops |
|---|---|
| Solid features | `sketch`, `extrude`, `cut`, `revolve`, `sweep`, `loft`, `rib`, `hole`, `fillet`, `chamfer`, `shell`, `pattern`, `dimension`, `edit`, `configuration`, `material`, `appearance`, `body_as_part` |
| Shapes without a sketch | `primitive`, `boolean`, `draft_angle`, `text`, `gear`, `sprocket`, `mesh` |
| Holes | `hole_wizard`, `advanced_hole` |
| Reference geometry | `plane`, `axis`, `point`, `coordinate_system`, `sketch3d` |
| Curves, surfaces | `curve`, `surface`, `surface_edit`, `thicken` |
| Sheet metal | `base_flange`, `edge_flange`, `hem`, `sheet_metal` |
| Weldments | `structural_member`, `weldment_trim`, `end_cap`, `gusset`, `weld_bead` |
| Simulation, machining | `fem`, `cam` |
| Assemblies | `component`, `fastener`, `mate`, `explode` |
| Drawings | `sheet`, `view`, `annotate`, `table` |
| Properties, output | `properties`, `save`, `export`, `render`, `scene`, `decal`, `macro`, `addin` |

Sketch planes are `top` (XY), `front` (XZ) and `right` (YZ). A `top` sketch extrudes towards +Z, a
`front` sketch towards −Y, a `right` sketch towards +X.

### Sketch entities

`line`, `centerline`, `rectangle`, `center_rectangle`, `circle`, `arc`, `arc_center`, `ellipse`,
`spline`, `polyline`, `polygon`, `slot`, `point`, `fillet`, `chamfer`. Their fields are in
[selectors.md](../src/freecad_mcp/skills/foundation/cad-plans/references/selectors.md). A sketch may
also hold `constraints` and `dimensions`.

## Generators

```yaml
features:
  - repeat: {count: 4, as: i, start: 1}
    features:
      - {id: "Boss_{i}_Sketch", op: sketch, plane: top, entities: [{type: circle, cx: $i * 20, cy: 30, radius: 4}]}
      - {id: "Boss_{i}", op: extrude, profile: "Boss_{i}_Sketch", depth: 10 + $i}
  - for_each: {as: d, values: [6, 8]}
    features: [...]
```

At most 500 rounds each and 2000 features in total. Use a `pattern` op for plain copies.

## Projects

```yaml
project: {name: Gearbox, code: GBX, revision: A}
units: mm
parameters: {wall: 4}                       # inherited; a document's own parameters win
output_dir: C:/Work/Gearbox
documents:
  - {id: housing, name: Housing, plan_file: housing.yaml, exports: [STEP]}
  - id: shaft
    name: "Shaft {length}"
    for_each: {as: length, values: [100, 150]}
    plan: {features: [...]}
  - id: gearbox
    type: assembly
    name: Gearbox
    plan: {features: [{id: Housing_1, op: component, file: "@housing", fixed: true}]}
  - {id: gearbox_drawing, drawing_of: gearbox, exports: [PDF], plan: {features: [...]}}
```

* `"@<doc id>"` stands for that document's saved file, and orders the documents.
* All documents are checked before anything is built.
* Each document is saved, gets `PartNo`, `Description` and `Revision`, is exported, then closed
  unless `keep_open` is set or it is the last one.
* A project resumes with its `prj-...` id. Finished documents are not built again.

## Layout and naming

**Adapt first.** When `output_dir` already holds FreeCAD files, the project follows their folders,
file-name pattern and next free number. `inspect_cad_plan` then reports `layout.source: detected`.

**Otherwise the standard layout:**

```
<output_dir>/<CODE>_<Name>/
  01_Parts/  02_Assemblies/  03_Drawings/  04_Sheet_Metal/
  05_Exports/<FORMAT>/  06_Renders/  07_Plans/
```

* Files are `<CODE>-<TYPE><NNNN>_<Description>.FCStd`, for example `GBX-P0001_Housing.FCStd`.
* Types: `P` part, `A` assembly, `SM` sheet metal, `W` weldment, `PB` purchased, each with its own
  counter.
* Every FreeCAD file ends in `.FCStd`, so a drawing is its model's name with `_Drawing`:
  `GBX-A0001_Gearbox_Drawing.FCStd`.
* The revision is a property. Only exports carry it: `GBX-P0001_Housing_RevA.step`.
* `naming: {template, width, start}` changes the pattern (`{code}`, `{type}`, `{seq}`, `{name}`), and
  `layout: flat` puts everything in `output_dir`.

Ids become names in FreeCAD's tree, so write `Base_Plate`, not `f1`.

## Selectors

```yaml
on:    {of: Base, select: top}
edges: {of: Base, type: straight, direction: z, count: all}
faces: {type: cylindrical, radius: 3.3, near: [10, 10, 0]}
```

| Key | Values |
|---|---|
| `of` | A feature id: only its faces or edges are candidates. In an assembly, a component id. |
| `select` | `top`, `bottom`, `front`, `back`, `right`, `left`, `+X` … `-Z`, `largest`, `smallest` |
| `type` | `planar`, `cylindrical`; `straight`, `circular` |
| `normal`, `direction` | an axis. A circle's direction is its own axis, so add `type: straight` for upright edges |
| `near` | `[x, y, z]`: the closest candidate |
| `radius` | round faces and edges |
| `index` | FreeCAD's number (`6` = `Face6`); numbers move when the model changes |
| `count` | `one` (default), `all` or a number |

A selector that matches too much fails and lists the candidates. It never picks one by chance.

## Results, failure and resume

```json
{"ok": true, "status": "done", "execution_id": "...", "plan_id": "...",
 "completed": ["Base_Sketch", "Base"], "failed": [], "verify": {"ok": true, "rebuild_errors": 0}}
```

* **A failed step** undoes its own changes. Everything before it stays; the plan as a whole is not
  rolled back. The run stops there, or with `stop_on_error: false` carries on.
* **Resume** with the corrected plan: `execute_cad_plan(plan, resume_from=<execution_id>)`. Finished
  steps whose feature is present are skipped. Unfinished steps may be edited, and new ones added after
  the finished ones.
* Resume is refused (`RESUME_MISMATCH`) for another document, or when a finished step was changed.
* A step that ran out of time is `unknown`. Resume looks for its feature before doing it again.
* Checkpoints are JSON files in `%LOCALAPPDATA%\freecad-mcp\executions` or
  `~/.freecad-mcp/executions` (`FREECAD_MCP_STATE_DIR`).
* **Verification** rebuilds the model and checks errors, every planned feature, and `expect`.

## Error codes

| Code | Meaning |
|---|---|
| `DSL_YAML_INVALID` | Not valid YAML or JSON, too large, or uses anchors. |
| `DSL_SCHEMA_INVALID` | Unknown key, wrong type or missing field. The message gives the place. |
| `DSL_VERSION_UNSUPPORTED` | `version` is given and is not 1. |
| `DSL_UNIT_INVALID`, `DSL_EXPRESSION_INVALID` | Unknown unit; unknown parameter or syntax that is not allowed. |
| `DSL_UNDEFINED_REFERENCE`, `DSL_REFERENCE_KIND` | An id that does not exist, or is the wrong kind of thing. |
| `DSL_DUPLICATE_ID`, `DSL_CIRCULAR_DEPENDENCY` | Two features share an id; steps depend on each other. |
| `DSL_UNSUPPORTED_OP` | Unknown op, or one that does not belong in this document type. |
| `DSL_SELECTOR_INVALID` | A malformed selector. |
| `DSL_GEOMETRY_INVALID`, `PROFILE_NOT_CLOSED` | A geometry mistake the numbers prove. |
| `FACE_SELECTION_AMBIGUOUS`, `EDGE_SELECTION_AMBIGUOUS` | Several candidates match; they are listed. |
| `SELECTOR_NO_MATCH` | Nothing matched. |
| `REQUIRES_ADDON`, `REQUIRES_GUI` | An add-on, or FreeCAD's window, is needed. |
| `UNSUPPORTED_CAPABILITY` | FreeCAD cannot do it. The message says why. |
| `TASK_RUNNING`, `STEP_OUTCOME_UNKNOWN` | FreeCAD is still working; a step ran out of time. |
| `RESUME_MISMATCH`, `VERIFICATION_FAILED` | See above. The details name what differs. |

## Examples

In [examples/plans/](../examples/plans/): `bracket.yaml`, `hole_pattern_plate.yaml` (holes, patterns,
generators), `sheet_metal_box.yaml`, `two_part_assembly.yaml`, and the projects `project_gearbox.yaml`
(parts, a family, an assembly and its drawing) and `drawing_package.yaml`. The live test suite builds
them.
