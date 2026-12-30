# Third-party notices

FreeCAD MCP Server is Copyright (c) 2026 Avishake Adhikary and licensed under
[GPL-3.0](LICENSE). It contains no third-party source code. This file credits what it builds on.

## Ideas

**freecad-mcp**, Copyright (c) 2025 Shirokuma (k tanaka), MIT License. An earlier FreeCAD MCP server.
Some ideas were taken from it and written anew here: not switching views while the user drags the
mouse, noticing a stuck task, falling back when a screenshot fails, notes pinned to a face, a parts
library, and reporting the loads FEM applied. No code was copied.

**solidworks-mcp-server**, Copyright (c) 2026 Avishake Adhikary, GPL-3.0. The sister project by the
same author. The plan language, runner, memory guard, installer and skills started from its code.

## Used at run time, not included

| Component | License | Used for |
|---|---|---|
| [FreeCAD](https://www.freecad.org) and what it ships (OpenCascade, Netgen, Gmsh, CalculiX, TechDraw templates, profiles, materials) | LGPL-2.1-or-later; parts have their own licenses | everything |
| [SheetMetal](https://github.com/shaise/FreeCAD_SheetMetal) add-on, tested with 0.8.32 | see the add-on | sheet metal, installed only when the user agrees |
| [Fasteners](https://github.com/shaise/FreeCAD_FastenersWB) add-on, tested with 0.6.10 | see the add-on | bolts, nuts, washers and pins, installed only when the user agrees |
| Python packages in `pyproject.toml` | see each package | the server process |

## Design

`.github/banner.svg` follows the
[design-language](https://github.com/AvishakeAdhikary/design-language) by Avishake Adhikary,
CC BY 4.0. Its lettering is drawn from fonts under the SIL Open Font License and stored as outlines;
no font file is included.

## Trademarks

FreeCAD is a trademark of its owners. This project is not affiliated with or endorsed by the FreeCAD
project.
