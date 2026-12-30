# Live test report

What was run in a real FreeCAD, what it showed, and what was not run.

**Setup:** FreeCAD 26.3.0, Windows 11, December 2026, in a throwaway FreeCAD profile with SheetMetal
0.8.32 and Fasteners 0.6.10. Every suite ran twice: headless, and with FreeCAD's window.

**Linux:** FreeCAD 26.3.0 and 1.1.3 with CalculiX 2.24 from conda-forge, headless, December 2026: on each,
114 passed and 15 skipped, because SheetMetal and Fasteners were not installed there. CI runs both.

## The suites

| Suite | Tests | Checks |
|---|---|---|
| `test_live_ops.py` | 81 | Every plan op and every variant of it, all 19 mates, all tables, drawings, configurations, FEM and CAM steps |
| `test_live_plans.py` | 23 | The example plans and the examples in the skills, rehearsal against real build, resume after a failure, parameters, undo, mated positions, numbered project files |
| `test_live_calls.py` | 9 | The single tools, called one by one: a part, an assembly and a drawing, catalogues, comments, macros |
| `test_live_tools.py` | 16 | Pictures without a window, a cantilever against the textbook, facing in every pattern, fillets that survive changes, G-code against the stock, STEP round trip, two agents on one FreeCAD, unsaved work, a whole MCP session over stdio |

They compare volumes, positions and files, not only success flags. `tests/test_op_coverage.py` makes
the offline suite fail when an op or variant has no live case.

The complete examples in the README and in this folder were built as well.

## What the coverage suite found and fixed

* Verification failed a plan that deleted a feature on purpose, or folded a sheet again.
* `width` mates failed when the four faces looked outwards.
* The plane of a `symmetric` mate was read as a parameter.
* A `slot` mate needed the pin first.
* An exploded step accepted only an edge as direction.
* A date in YAML became a date object instead of text.
* The explicit forms `type: offset` and `type: two_planes` were refused.
* A mutual trim could keep both pieces, and a loft along one guide failed.

## Findings about FreeCAD 26.3

* **Gmsh** did not start on the test machine: the bundled `gmsh.exe` needs `libomp140.x86_64.dll`,
  which was not there. FEM falls back to Netgen, which is built in. `FREECAD_MCP_GMSH` points to
  another Gmsh.
* **Post processors.** Good output: `grbl`, `linuxcnc`, `mach3_mach4`, `fanuc`, `dynapath`,
  `dynapath_4060`, `fangling`, `jtech`, `kineticncbeamicon2`, `marlin`, `masso_g3`, `philips`,
  `smoothie`, `uccnc`, `wedm`, `svg`. No program end: `centroid`, `estlcam`, `fablin`, the `generic`
  ones, `haas` (which does not stop the spindle either), `opensbp`, `rrf`. Broken: `heidenhain`, `rml`,
  `snapmaker`, `nccad`, and `dxf`, which writes an empty file. `cam_job` warns about them.
* **3D surfacing** needs OpenCAMLib, which FreeCAD does not ship.
* **Threads.** The hole feature reports a wrong thread diameter for the smallest size of a standard.
  The server uses the standard's own table.
* **Drawings.** With a window, views are computed in the background, and exporting a PDF crashes
  FreeCAD when the sheet's tab is not open. The server waits for the views and opens the tab.
* **Invisible export.** With a display present, Qt's `offscreen` platform still tries GLX and FreeCAD
  ends, so the server hides the display. Before 26.3, FreeCAD can also wait for ever on its own
  notification popup; the server keeps Qt's warnings out of it.
* **Locked screen.** On a locked Windows session, each call to a FreeCAD window can take about four
  seconds. Headless is not affected.

## Speed and tokens

The mounting bracket took 14 calls step by step and one call as a plan, with the same volume to the last
digit. The plan needed about an eighth of the input tokens. Those counts are estimates from the number
of characters. See [benchmarks](../benchmarks/README.md).

## Not run

* macOS, and FreeCAD's window on Linux.
* FreeCAD releases other than 26.3 and 1.1.3, and [1.1.3 in a window or with add-ons](version-compatibility.md).
* The installers end to end. They were linted and tested against temporary folders; CI runs them.
* Two servers closing documents at the same time under real memory pressure (tested offline only).
* A note pinned by a real right-click (its storage and reading were tested).
* Downloading an add-on inside the automated suite. It was done by hand.
