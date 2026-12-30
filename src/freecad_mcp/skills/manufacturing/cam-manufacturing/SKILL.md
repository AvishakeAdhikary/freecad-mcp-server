---
name: cam-manufacturing
description: Turn a FreeCAD part into milling G-code in one call - stock, tools, facing, profiles with tabs, pockets, adaptive clearing, drilling, tapping, boring, thread milling, deburring and engraving - with a check for cuts into the part and material left standing. Use for CNC programs, tool paths, machining setups and G-code export.
---

# CAM manufacturing

## Routing (strict, in this order)

1. **`execute_cad_plan`** when the part is being built or changed: a `cam` op at the end of the
   plan models it and writes the program in one call.
2. **`run_batch`**: read the part (`analyze_model` holes and pockets, `get_view`) before planning
   the setup, or run one `cam_job` per side.
3. **A single typed tool**: `cam_job(action="create")` on an open part, or `action="results"`
   to check, picture or export again.
4. **`execute_python`, last resort**: a path type no operation reaches. State the gap first.

## Inputs to confirm

A wrong assumption here breaks tools or parts. Ask for what is missing:

* the machine and its controller (this sets `post`), and its fastest spindle speed (`max_speed`);
* the stock: size and material, how it is held, and which side is up;
* where program zero is (`origin`);
* the tools that are really in the machine: type, diameter, cutting height.

## Operations, in the usual order

| Operation | Does |
|---|---|
| `face` | levels the top of the stock down to the part |
| `adaptive` | clears a pocket with an even load; best for roughing metal |
| `pocket` | clears a pocket; `faces` are its floors |
| `drill`, `tap` | round holes of the tool's size, by default all of them |
| `bore`, `thread_mill` | holes larger than the tool, and inside threads |
| `profile` | cuts around the part; `tabs` hold it in the stock. Do it last |
| `deburr`, `engrave` | chamfers edges; follows edges or a sketch such as text |

Each names its `tool` by number or name when more than one fits. Fields:
`describe_cad_ops(ops=["cam"])`. Speeds and feeds are estimated from `material` when left out;
tell the user they are a starting point.

## Example: a plate with a pocket and holes

```yaml
document: {type: part, mode: new, name: Cover_Plate}
units: mm
features:
  - {id: Plate_Sketch, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 50}]}
  - {id: Plate, op: extrude, profile: Plate_Sketch, depth: 12}
  - {id: Pocket_Sketch, op: sketch, on: {of: Plate, select: top}, entities: [{type: circle, cx: 40, cy: 25, radius: 14}]}
  - {id: Pocket, op: cut, profile: Pocket_Sketch, depth: 6}
  - {id: Mount_Holes, op: hole_wizard, type: hole, on: {of: Plate, select: top}, at: [[8, 8, 12], [72, 8, 12], [72, 42, 12], [8, 42, 12]], fastener: DrillSizes, size: "5", end: through_all}
  - id: Milling
    op: cam
    material: aluminium
    stock: {margin: 4, top: 1}
    origin: stock_corner
    post: grbl
    tools: [{type: endmill, diameter: 6}, {type: drill, diameter: 5}]
    operations:
      - {type: face, tool: 1}
      - {type: pocket, faces: {of: Pocket, normal: +Z}, tool: 1}
      - {type: drill, tool: 2}
      - {type: profile, tool: 1, tabs: 4}
```

Add `path: "C:/work/plate.nc"` to write the G-code.

## Read the check before handing over a program

The tool paths are run against the stock. Look at every line of the answer:

* **a cut into the part**: wrong tool, side or depth. Fix it; never pass it on.
* **material left standing**: a corner tighter than the tool, or a missing operation. Add a smaller
  tool, or tell the user what stays.
* **a rapid move through material**: a crash. Fix the stock or the order.
* the lowest Z against the table and clamps, and the estimated time.

`show: result` returns a picture of the machined stock; `show: path` the tool paths.

## Two sides

One job per side: `side: top`, then a second job with `side: bottom` and its own `origin`. The part
is turned, not the program. The second job starts from full stock, so give it the stock that
is left.

## Post processors

* Tested with a proper program end: `grbl`, `linuxcnc`, `mach3_mach4`, `fanuc`, `marlin`, `masso_g3`,
  `smoothie`, `uccnc`, `dynapath`, `philips`.
* `haas`, `opensbp`, `rrf`, `estlcam` and `generic` write **no program end**, and `haas` does not
  stop the spindle: say so, and let the user add it.
* `heidenhain`, `nccad`, `rml`, `snapmaker` and `dxf` fail in FreeCAD 26.3.

## Limits to state in the report

* The check sees one height per place: undercuts, clamps, the tool holder and the machine's travel are
  not checked. The user must simulate or dry-run the program on the machine.
* Curved 3D surfaces need OpenCAMLib, which FreeCAD does not ship: finishing passes over free-form
  shapes are not available. Turning (lathe) is not either.

## Hand-offs

Geometry changes: `part-design`. Is it sensible to machine at all: `manufacturing-review`. The
drawing for the shop: `drawing-release`.

## Last resort

`execute_python` only for a path type no operation reaches; name the gap first and report exactly
what ran. It has no checkpoint or resume.
