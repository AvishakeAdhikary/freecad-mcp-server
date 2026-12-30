# Version compatibility

| FreeCAD | Level | Meaning |
|---|---|---|
| 26.3 | `verified` | The live suite passes on Windows 11, headless and in a window. |
| 1.0 and later | `compatible` | The code allows for it, but nobody has run the suite on it. |
| before 1.0 | `unsupported` | It has no Assembly workbench. |

`connect_freecad` reports the level as `version_support`. The list is `VERIFIED_FREECAD` in
`src/freecad_mcp/__init__.py`.

Python 3.10 or later is needed for the server; `uv` installs it. FreeCAD uses its own Python, and
nothing is installed into it.

## Differences between releases

* Patterns in two directions need FreeCAD 1.1 or later. Before that they return
  `UNSUPPORTED_CAPABILITY`; use two patterns.
* Everything else that differs is looked up in the running FreeCAD, not decided by its version.
  `get_freecad_info` reports the workbenches, solvers and add-ons it found.

## Operating systems

| System | State |
|---|---|
| Windows 11 | Live-verified |
| Linux | Offline suite and a headless live job in CI |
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
