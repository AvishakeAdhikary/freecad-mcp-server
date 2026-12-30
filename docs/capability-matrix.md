# Capability matrix

What the server can do, how that was checked, and what FreeCAD cannot do. It doubles as the parity
list against the sister project, `solidworks-mcp-server`: 58 tools and 54 plan ops there, all present
here.

* **live**: the live suite builds it in FreeCAD 26.3, headless and in a window, and checks the result.
* **live, by hand**: run in FreeCAD 26.3 during development, not in the automated suite.
* **offline**: covered by the offline tests only.
* **unsupported**: FreeCAD has no such function. The tool returns `UNSUPPORTED_CAPABILITY` and the
  nearest alternative.

## Tools

| Tools | FreeCAD route | Status |
|---|---|---|
| `connect_freecad`, `get_freecad_info`, `set_units` | the bridge | live |
| `new_document`, `open_document`, `save_document`, `close_document`, `activate_document`, `list_documents`, `rebuild_document`, `export_document` | App documents, Import, Mesh, TechDraw | live |
| `set_configuration` | a configuration table in the parameter spreadsheet | live |
| `create_sketch`, `edit_sketch`, `exit_sketch`, `add_sketch_entities`, `add_sketch_constraint`, `add_sketch_dimension` | Sketcher | live |
| `extrude_feature`, `add_edge_feature`, `create_shell`, `create_rib`, `create_hole`, `create_pattern`, `add_reference_geometry` | PartDesign; a rib is a thin pad | live |
| `modify_dimension`, `edit_feature`, `set_material` | properties, spreadsheet, material library | live |
| `sheet_metal_feature` | SheetMetal add-on; tab and slot with Part | live |
| `insert_component`, `add_mate`, `analyze_assembly`, `exploded_view`, `save_body_as_part` | Assembly workbench | live |
| `create_drawing_view`, `annotate_drawing`, `analyze_drawing` | TechDraw | live |
| `analyze_model`, `get_selection`, `compare_documents` | Part, Gui selection | live |
| `appearance`, `scene`, `decal`, `render` | view properties, image planes, Coin3D | live |
| `add_addin`, `remove_addin` | FreeCAD's add-on catalogue | live, by hand (both add-ons installed) |
| `execute_cad_plan`, `inspect_cad_plan`, `describe_cad_ops`, `run_batch` | the plan runner | live |
| `browse_hole_standards`, `browse_fasteners`, `browse_weldment_profiles`, `list_drawing_resources` | PartDesign tables, Fasteners add-on, `profiles.csv`, TechDraw templates | live |
| `manage_memory` | document list, leases | live; leases between two servers offline |
| `execute_python`, `run_macro`, `get_skill` | Python in FreeCAD | live |

Four tools have FreeCAD names: `connect_solidworks` → `connect_freecad`, `get_solidworks_info` →
`get_freecad_info`, `browse_hole_wizard` → `browse_hole_standards`, `browse_toolbox` →
`browse_fasteners`.

**Only in this server, all live:** `get_view`, `parameters`, `fem_analysis`, `cam_job`,
`review_comments`, `browse_parts_library`, `history`. Pinning a note by a real right-click was not
tried.

## Plan ops

Every op and every variant below has a case in `tests/integration/op_cases.py` or its own live test,
unless noted.

| Group | Variants | Status |
|---|---|---|
| `sketch` | 15 entity types, constraints, dimensions, on planes and faces | live |
| `extrude`, `cut` | blind, through all, up to a face, mid-plane, thin, draft, separate body | live |
| `revolve`, `sweep`, `loft` | added and cut | live |
| `rib`, `hole`, `fillet`, `chamfer`, `shell` | | live |
| `pattern` | linear, two directions, circular, mirror | live |
| `dimension`, `edit`, `configuration`, `material`, `appearance`, `body_as_part` | suppress, unsuppress, delete, roll back | live |
| `hole_wizard`, `advanced_hole` | counterbore, countersink, straight, tapped, pipe tap, slots; stacks from both sides | live |
| `primitive`, `boolean`, `draft_angle`, `text`, `gear`, `sprocket`, `mesh` | new here | live |
| `plane` | offset, angle, parallel, perpendicular, normal to curve, midplane, three points, tangent, coincident, live section | live |
| `axis`, `point`, `coordinate_system`, `sketch3d` | every type | live |
| `curve` | points, reference points, helix, spiral, split line (4 kinds), projected, composite | live |
| `surface` | extrude, revolve, sweep, loft, boundary, fill, planar, offset, ruled, radiate, mid, flatten, parting, from mesh | live |
| `surface_edit`, `thicken` | trim, untrim, extend, knit, delete face, replace face, delete hole, cut | live |
| `structural_member`, `weldment_trim`, `end_cap`, `gusset`, `weld_bead` | mitre and butt corners, four trims | live |
| `base_flange`, `edge_flange`, `hem`, `sheet_metal` | five hems, miter, swept, tab and slot, sketched bend, forming tool, flat, fold | live |
| `component`, `fastener`, `explode` | | live |
| `mate` | 19 types | live |
| `sheet`, `view`, `annotate` | | live |
| `table` | general, BOM, hole, revision, cut list, weld, bend, punch, general tolerance | live |
| `fem`, `cam` | new here | live; each load type and CAM operation by hand |
| `properties`, `save`, `export`, `render`, `scene`, `decal`, `macro` | | live |
| `addin` | | live, by hand |

Three that did not work in SolidWorks 2023 work here: gussets, advanced holes, and tab and slot.

## Not available in FreeCAD

| SolidWorks | Here | Why |
|---|---|---|
| `path` mate | unsupported | The assembly solver has no joint that follows a curve. A straight path is a `slot` or `concentric` mate. |
| `cam` mate | round eccentric only | The solver follows cylinders, not free profiles. |
| `vent` | unsupported | No such feature. Cut a sketch with the openings. |
| `surface` type `freeform` | unsupported | No push-and-pull surface tool. Use `fill`, `loft` or `boundary`. |
| Ray-traced `render`, job status and cancel | studio picture, finished when the call returns | FreeCAD has no ray tracer. `job_id` is gone. |
| Scene files, environment lighting, reflections | unsupported | No equivalent. |
| Decal masks, decals on curved faces | unsupported | Pictures lie on flat faces. Use a transparent PNG. |
| Appearance files (`p2m`) | replaced by `material` | The format is SolidWorks' own. |
| Exploded views per configuration | per assembly | They belong to the assembly. |
| Sub-assembly configurations | unsupported | Use a second assembly file. |
| Scaled components | unsupported | A link in an assembly keeps its size. |
| Hole ends up to a vertex or surface | unsupported | Hole ops take depth, through all or the next face; cut a sketch up to a face instead. |
| Surface extrude ends other than blind and mid-plane | unsupported | Use `depth`. |
| Extend a surface up to something | by distance only | |
| Several guides in a swept surface | one guide | Use a loft. |
| Flatten several faces at once | one face per op | |
| Grow a spline surface with `untrim` | untrim only | |
| Suppress or roll back anything | features inside a body | FreeCAD has no history for other objects. |
| Pattern a pattern together with other features | unsupported | Pattern the originals. |
| Shaded drawing views | drawn with hidden lines removed | TechDraw draws lines. The answer says so. |
| Table templates | unsupported | FreeCAD has none. |
| Read-only opening | unsupported | No such mode. |
| Editing mates made in the window | delete and add again | Their settings cannot be read back. |
| Opening SolidWorks, CATIA, NX, Inventor, Creo or Parasolid files | unsupported | FreeCAD cannot read them. Export STEP there. |
| `run_macro` argument `module` | replaced by `arguments` | FreeCAD macros have no modules. |

New features have limits as well: internal helical gears, 3D surfacing and turning in CAM, and
non-linear FEM are not available.

## Needs something extra

| Feature | Needs |
|---|---|
| Sheet metal except tab and slot | SheetMetal add-on (`REQUIRES_ADDON`) |
| Fasteners | Fasteners add-on (`REQUIRES_ADDON`) |
| `get_selection`, `get_view(view="current")`, pinning notes | FreeCAD's window (`REQUIRES_GUI`) |
| Two-direction patterns | FreeCAD 1.1 or later |
| `cam` facing with pattern `one_way` | FreeCAD 26.3 or later |

## Skills, protocols, catalogues

| SolidWorks server | Here |
|---|---|
| 8 skills in 6 departments | the same 8, rewritten for FreeCAD, plus `simulation-fem` and `cam-manufacturing` |
| Skills over MCP, prompts, `get_skill`, native copies | the same |
| Installer: 8 clients, 3 scopes, WSL | the same, plus the FreeCAD add-on |
| Memory guard, checkpoints, resume, projects, layouts | the same |
| Generated tool and op references | the same |
