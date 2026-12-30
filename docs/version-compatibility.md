# Version compatibility

| FreeCAD | Level | Meaning |
|---|---|---|
| 26.3 | `verified` | The live suite passes on Windows 11, headless and in a window. |
| 1.0 and later | `compatible` | The code allows for it. On 1.1.3 the live suite passes on Linux, headless, also in CI. 1.0 was not run. |
| before 1.0 | `unsupported` | It has no Assembly workbench. |

`connect_freecad` reports the level as `version_support`. The list is `VERIFIED_FREECAD` in
`src/freecad_mcp/__init__.py`.

Python 3.10 or later is needed for the server; `uv` installs it. FreeCAD uses its own Python, and
nothing is installed into it.

## Differences between releases

* Patterns in two directions need FreeCAD 1.1 or later. Before that they return
  `UNSUPPORTED_CAPABILITY`; use two patterns.
* `cam` facing uses `MillFacing`, which is new in 26.3. Before that it uses `MillFace`: `zigzag` is the
  same, `spiral` cuts rings instead, and `one_way` returns `UNSUPPORTED_CAPABILITY`; use `zigzag`.
* Before 26.3 FreeCAD can lose the edges under a fillet or chamfer when the part below changes ("Invalid
  edge link"). The server finds each edge again by the two faces it lies between. If that is not certain,
  the change is refused with `REBUILD_FAILED`; make the fillet again after the change.
* Everything else that differs is looked up in the running FreeCAD, not decided by its version.
  `get_freecad_info` reports the workbenches, solvers and add-ons it found.

Not run on 1.1.3: FreeCAD's window, sheet metal and fasteners.

Development snapshots between releases are not supported. The one of 2026-09-16 on conda-forge joins
sketch chamfers at the wrong point, and sorts above 26.3, so ask for `freecad=26.3` there.

## Operating systems

| System | State |
|---|---|
| Windows 11 | Live-verified |
| Linux | The live suite passes headless on FreeCAD 26.3 and 1.1.3 from conda-forge, also in CI. Not run: the window, sheet metal, fasteners |
| macOS | FreeCAD is searched for in `/Applications`; not run live |
| WSL | Uses a Linux FreeCAD, else the one on the Windows host |

## Verify another release

```bash
export FREECAD_MCP_LIVE=1
export FREECAD_MCP_EXE=/path/to/FreeCAD
export FREECAD_MCP_TEST_PROFILE=/tmp/fc-profile
FREECAD_MCP_MODE=headless uv run pytest -m live
FREECAD_MCP_MODE=gui uv run pytest -m live
```

If both pass, add the release to `VERIFIED_FREECAD` and to
[live-test-report.md](live-test-report.md).
