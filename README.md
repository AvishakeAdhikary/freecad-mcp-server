<p align="center">
  <img src=".github/banner.svg" alt="freecad-mcp-server: Parts, assemblies, drawings, FEM and CAM from any AI agent, in one call, checked by FreeCAD's own geometry kernel." width="100%">
</p>

<h1 align="center">FreeCAD MCP Server</h1>

<p align="center">
  <a href="https://github.com/AvishakeAdhikary/freecad-mcp-server/actions/workflows/ci.yml"><img src="https://github.com/AvishakeAdhikary/freecad-mcp-server/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0-blue" alt="License: GPL-3.0"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-blue" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-0078D6" alt="Platform: Windows, Linux, macOS">
  <img src="https://img.shields.io/badge/FreeCAD-1.0%2B-red" alt="FreeCAD 1.0+">
  <a href="https://modelcontextprotocol.io"><img src="https://img.shields.io/badge/MCP-server-6f42c1" alt="MCP server"></a>
  <a href="https://github.com/AvishakeAdhikary/freecad-mcp-server/commits/main"><img src="https://img.shields.io/github/last-commit/AvishakeAdhikary/freecad-mcp-server" alt="Last commit"></a>
</p>

Drive FreeCAD from any MCP client (Claude Code, Claude Desktop, Cursor, VS Code, Codex and others),
in the window you are working in or without one. It is built to need **few calls and few tokens**:
an agent writes one short plan, and the server builds, checks, saves and exports the whole job.

65 tools for parts, assemblies, drawings, sheet metal, weldments, simulation and machining, plus:

* a validated YAML **CAD plan language** with 63 ops. One call builds a part, or a whole
  **project** of parts, assemblies and drawings with standard file names and folders. It has loops,
  parameters that stay live in the model, and resume after a failure ([docs/dsl.md](docs/dsl.md));
* **geometry checks** at three points: impossible outlines are refused before anything is built, a
  plan can be rehearsed in a hidden document, and a failed step comes back with the other steps that
  would fail and a size that works;
* **`get_view`**: a picture of the model or drawing for the agent, also when FreeCAD has no window;
* **`run_batch`**: any chain of tool calls in one round trip;
* **simulation and machining**: stress, vibration, buckling and heat with CalculiX, and G-code that
  is checked against the stock for cuts into the part;
* **ten workflow skills**, delivered to every client ([docs/agent-workflows.md](docs/agent-workflows.md));
* a **memory guard** that closes idle, saved documents when memory runs low and never touches
  unsaved work, and is safe with several agents;
* read-only catalogs (`browse_hole_standards`, `browse_fasteners`, `browse_weldment_profiles`,
  `list_drawing_resources`, `browse_parts_library`), so names are looked up, not guessed.

**Install in one line** (details in [Install](#install)):

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/AvishakeAdhikary/freecad-mcp-server/main/scripts/install.ps1 | iex"
```

```bash
# Linux, macOS, WSL
curl -LsSf https://raw.githubusercontent.com/AvishakeAdhikary/freecad-mcp-server/main/scripts/install.sh | sh
```

Live-verified on **FreeCAD 26.3** on Windows, with and without a window: every modelling op and variant is
built there by the test suite. What FreeCAD cannot do returns `UNSUPPORTED_CAPABILITY` with the
reason. See the [capability matrix](docs/capability-matrix.md) and the
[live test report](docs/live-test-report.md).

## Demo

A real Claude Code session builds a mounting bracket with this server, one tool call per step
(left), and FreeCAD's window during the same session (right). Both run on one clock, at 1.5× speed.

<table align="center">
  <tr>
    <td align="center">
      <img src="docs/media/claude-session.gif" alt="Claude Code calling the FreeCAD MCP tools to build a bracket" width="380">
    </td>
    <td align="center">
      <img src="docs/media/freecad-build.gif" alt="FreeCAD building the bracket step by step" width="440">
    </td>
  </tr>
</table>

The session went step by step to make it visible. As a [CAD plan](#the-same-part-as-a-cad-plan) the
bracket is one call.

---

## Design

```
MCP client ──stdio── freecad-mcp server ──localhost socket + token── bridge inside FreeCAD
                     tools, plan language,                           the CAD operations,
                     checkpoints, memory, skills                     on FreeCAD's main thread
```

**Runs inside FreeCAD, not beside it.** FreeCAD's API works only on its main thread. A small add-on
starts a bridge there; the server sends each operation over a local socket that needs a token only
your user account can read. An operation that outlives its time limit is reported as
`TASK_RUNNING` and never sent twice.

**Uses the FreeCAD you have open.** The server connects to a running FreeCAD that has the add-on,
else opens a window, else runs headless. `FREECAD_MCP_MODE` picks one. In your window you see every
feature appear, each call is one undo step, and `history` can undo.

**One geometry kernel.** Plans are checked by FreeCAD itself, not by a second CAD library that might
disagree. A successful build does no extra work; the checks run only when something fails or when
you ask for a rehearsal.

**Editable results.** Parts are ordinary FreeCAD models: sketches with constraints and dimensions,
PartDesign features, a spreadsheet of parameters, Assembly joints, TechDraw pages. You can carry on
by hand.

---

## Version support

`connect_freecad` reports `version_support`:

| `level` | Meaning |
|---|---|
| `verified` | The live test suite passes on this release: **26.3**. |
| `compatible` | FreeCAD 1.0 or later. The code is written for it. CI runs 1.1.3 headless on Linux; the others have not been run. |
| `unsupported` | Older than 1.0. The Assembly workbench is missing there. |

See [docs/version-compatibility.md](docs/version-compatibility.md) for how to verify another release.

---

## Selection: by meaning, or by number

Faces and edges are picked by what they are:

```yaml
edges: {of: Base_Plate, type: straight, direction: z, count: all}   # the four corners
on:    {of: Base_Plate, select: top}
faces: {type: cylindrical, radius: 5, near: [20, 20, 0]}
```

A selector never guesses: when it matches more than it should, the error lists the candidates.
The same selectors work in plans, in mates and in `analyze_model(select=...)`.

Tools also take **numbers**, and they are FreeCAD's own: `6` is `Face6`, as in the window's status
bar. `get_view(labels="faces")` draws them on the picture. `get_selection` returns what the user
clicked, in the same numbers.

Z is up. `top` is +Z, `front` is −Y, `right` is +X.

---

## Install

### One line (recommended)

The commands are at the top of this page. The installer:

1. installs [uv](https://docs.astral.sh/uv/) if it is missing;
2. fetches the server into `%LOCALAPPDATA%\freecad-mcp\server` (or
   `~/.local/share/freecad-mcp/server`);
3. runs `uv sync`, which also provides Python;
4. asks for the **scope** (global, one project, or one project just for you) and the **clients** it
   finds: Claude Code, Claude Desktop, Cursor, VS Code, Antigravity, Gemini CLI, Codex, Windsurf;
5. puts the FreeCAD MCP add-on into FreeCAD, so an open FreeCAD can be driven.

Run it again to update. Skills you edited are never overwritten.

* **FreeCAD:** version 1.0 or later, from [freecad.org](https://www.freecad.org/downloads.php). It is
  found automatically; set `FREECAD_MCP_EXE` when it is somewhere unusual. Without FreeCAD, writing
  and checking plans still works.
* **WSL:** uses a Linux FreeCAD if there is one, else the FreeCAD on the Windows host.
* **Without questions:** set `FREECAD_MCP_SCOPE`, `FREECAD_MCP_CLIENTS` (a comma list, `all` or
  `detected`), `FREECAD_MCP_PROJECT_DIR` and `FREECAD_MCP_YES=1`. `FREECAD_MCP_NO_ADDON=1` leaves
  FreeCAD alone, `FREECAD_MCP_REF` picks a branch or tag.

Afterwards, from the install directory:

```bash
uv run freecad-mcp doctor        # FreeCAD, add-on, registered clients, memory
uv run freecad-mcp install       # register more clients or another scope
uv run freecad-mcp uninstall     # remove the entries, the skills and the add-on
```

### Manual

```bash
git clone https://github.com/AvishakeAdhikary/freecad-mcp-server.git C:/freecad-mcp
cd C:/freecad-mcp
uv sync
uv run freecad-mcp install       # or register by hand:
claude mcp add freecad -- uv run --directory C:/freecad-mcp freecad-mcp
```

Any other MCP client:

```json
{
  "mcpServers": {
    "freecad": {
      "command": "uv",
      "args": ["run", "--directory", "C:/freecad-mcp", "freecad-mcp"]
    }
  }
}
```

### FreeCAD add-ons for sheet metal and fasteners

FreeCAD ships neither. Both come from free community add-ons that the server installs only when you
agree: ask the agent, or call `add_addin("sheetmetal")` and `add_addin("fasteners")`. No restart is
needed. Until then those features return `REQUIRES_ADDON`. See [docs/addins.md](docs/addins.md).

### Skills in every client

| Department | Skills |
|---|---|
| Foundation | `cad-plans`: the plan language every role uses |
| Engineering | `part-design`, `assembly-integration`, `weldment-frames`, `simulation-fem` |
| Documentation | `drawing-release` |
| Manufacturing | `manufacturing-review`, `cam-manufacturing` |
| Quality | `quality-validation` |
| Administration | `cad-administration` |

| Client | How the skills arrive |
|---|---|
| VS Code Copilot, fast-agent, MCP Inspector | Skills over MCP (`skills/list`, `skill://` resources) |
| Claude Code, Codex | Native skills installed by `freecad-mcp install` (`freecad-*`), triggered automatically |
| Claude Code | Slash commands `/mcp__freecad__<skill>` (MCP prompts) |
| Everyone else | The catalog in the server instructions, and the `get_skill` tool |

---

## Units

Lengths default to **millimetres**. Every tool takes an optional `unit` (`mm`, `cm`, `m`, `um`,
`in`, `ft`), `set_units("in")` changes the default for the session, and a plan has its own `units:`
and suffixes such as `"0.5in"`. Angles are always degrees. An unknown unit is an error.

---

## Tools

Every parameter, type and default is in the generated [docs/tools.md](docs/tools.md).

### CAD plans and batches
| Tool | Purpose |
|---|---|
| `execute_cad_plan` | Build a part or a whole project in one call: checkpoints, resume, verification. |
| `inspect_cad_plan` | Check a plan without changing anything; `geometry=true` rehearses it in a hidden document. |
| `describe_cad_ops` | Fields, units, defaults and an example of any op. |
| `run_batch` | Any chain of tool calls in one round trip; `$ref` passes results along. |

### Connection and add-ons
| Tool | Purpose |
|---|---|
| `connect_freecad` | Connect, starting FreeCAD if needed. Optional: every tool connects by itself. |
| `get_freecad_info` | Version, workbenches, solvers, add-ons and settings. |
| `set_units` | Default length unit for the session. |
| `add_addin`, `remove_addin` | Install or enable a FreeCAD add-on; switch one off. |

### Documents
| Tool | Purpose |
|---|---|
| `new_document`, `open_document`, `save_document`, `close_document` | `.FCStd` files, and imports from STEP, IGES, BREP, STL, 3MF, OBJ, DXF and more. |
| `activate_document`, `list_documents`, `rebuild_document` | Switch, list, recompute with every feature error. |
| `export_document` | STEP, IGES, BREP, GLTF, STL, 3MF, OBJ, IFC, PDF, SVG, DXF, DWG, JPG, PNG and more, several at once. |
| `parameters` | The model's named values: read, set, link to dimensions, and configurations. |
| `set_configuration` | Switch to a size variant. |
| `history` | Undo or redo, the user's changes included. |

### Sketches and features
| Tool | Purpose |
|---|---|
| `create_sketch`, `edit_sketch`, `exit_sketch` | On a plane or a flat face. |
| `add_sketch_entities` | Any number in one call: lines, polylines, rectangles, circles, arcs, ellipses, splines, polygons, slots, fillets, chamfers. |
| `add_sketch_constraint`, `add_sketch_dimension` | Constraints and driving sizes; reports whether the sketch is fully defined. |
| `extrude_feature` | Boss, cut, revolve, sweep, loft, thin. |
| `add_edge_feature`, `create_shell`, `create_rib`, `create_hole` | Fillets, chamfers, walls, ribs, plain holes. |
| `add_reference_geometry`, `create_pattern` | Planes, axes, points, coordinate systems; linear, circular, mirror. |
| `modify_dimension`, `edit_feature`, `set_material` | Change a size, a feature's definition or its state; assign a material. |
| `sheet_metal_feature` | Base, edge, miter and swept flanges, hems, sketched bends, forming tools, tab and slot, flat pattern. [docs/sheet-metal.md](docs/sheet-metal.md) |

Threaded and countersunk holes, surfaces, curves, weldments, gears, text and booleans are plan ops:
`describe_cad_ops()` lists all 63.

### Assemblies
| Tool | Purpose |
|---|---|
| `insert_component`, `add_mate` | Place parts and mate them: 19 types, gears, screws, hinges, slots and racks included. [docs/assemblies.md](docs/assemblies.md) |
| `analyze_assembly` | Components, mates, redundant mates and free motions, interference, and driven motion. |
| `exploded_view`, `save_body_as_part` | Exploded views; one body to its own file. |

### Drawings
| Tool | Purpose |
|---|---|
| `create_drawing_view` | Standard, isometric, section and flat-pattern views. |
| `annotate_drawing` | Model dimensions, centre marks, hole callouts, dimensions, notes. |
| `analyze_drawing` | Sheets, views, dimensions and tables. |

Sheets, title blocks and tables (parts list, holes, revisions, cut list, welds, bends, punches,
general tolerances) are plan ops.

### Seeing and checking
| Tool | Purpose |
|---|---|
| `get_view` | A picture of the model or drawing, with face, edge or component numbers on request. |
| `analyze_model` | Mass, bodies, faces, edges, features, measurements, sections, and a health check. |
| `get_selection`, `review_comments` | What the user selected; notes the user pinned to a face by right-click. |
| `compare_documents` | Volume, area, size and topology of two files, with a verdict. |

### Simulation and machining
| Tool | Purpose |
|---|---|
| `fem_analysis` | Static, frequency, buckling and thermal analysis in one call, with a results picture. |
| `cam_job` | Stock, tools, operations, a check for cuts into the part, and G-code. |

### Catalogs
`browse_hole_standards`, `browse_fasteners`, `browse_weldment_profiles`, `browse_parts_library` and
`list_drawing_resources` look up the names plan ops take.

### Pictures
| Tool | Purpose |
|---|---|
| `appearance`, `scene`, `decal` | Colours and materials, background, lights, cameras, display states, images on faces. |
| `render` | A presentation picture with perspective, shadows and a floor. [docs/rendering.md](docs/rendering.md) |

### Memory, skills, scripts
| Tool | Purpose |
|---|---|
| `manage_memory` | Memory status, release idle documents, pin one. |
| `get_skill` | The workflow skills, for clients without native skills. |
| `execute_python`, `run_macro` | Python inside FreeCAD, for what no tool covers; existing `.FCMacro` files. |

---

## Result format

Every tool returns the same JSON, so an agent can branch on `ok`:

```json
{
  "ok": true,
  "op": "extrude_feature",
  "message": "Created Pad (boss).",
  "data": {"feature": "Pad", "feature_type": "boss",
           "body": {"bodies": 1, "faces": 6, "edges": 12, "volume_mm3": 38400.0}},
  "state": {"document": "Part", "type": "PART"}
}
```

A failure carries a stable code and the next action:

```json
{
  "ok": false,
  "op": "add_edge_feature",
  "error": {
    "code": "INVALID_INDEX",
    "message": "There is no edge 99.",
    "hint": "Valid numbers run 1..12 (6 is Edge6)."
  }
}
```

---

## Example: a bracket, start to finish

```
new_document(doc_type="part")
create_sketch(plane="top")
add_sketch_entities(entities=[{"entity_type": "rectangle", "x1": 0, "y1": 0, "x2": 80, "y2": 60}])
extrude_feature(depth=8)
analyze_model(analysis_type="edges", axis=[0, 0, 1])          # the upright edges
add_edge_feature(feature_type="fillet", size=6, edge_indices=[1, 2, 5, 8])
get_view()
```

### The same part as a CAD plan

```yaml
document: {type: part, mode: new}
units: mm
parameters: {width: 80, depth: 60, thickness: 8}
features:
  - {id: Plate_Sketch, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: $width, y2: $depth}]}
  - {id: Plate, op: extrude, profile: Plate_Sketch, depth: $thickness}
  - {id: Bore, op: hole, on: {of: Plate, select: top}, at: [$width / 2, $depth / 2, $thickness], diameter: 10, through_all: true}
  - {id: Corners, op: fillet, radius: 6, edges: {of: Plate, type: straight, direction: z, count: all}}
  - {id: Steel, op: material, material: Steel-S235JR}
```

One call, no lookups. Afterwards `parameters(action="set", values={"width": 100})` resizes the part.
On the bracket in `examples/plans/`, the plan needed about **an eighth of the input tokens** of the
step-by-step calls ([benchmarks](benchmarks/README.md)). More plans are in
[examples/plans/](examples/plans/).

---

## Configuration

Set `FREECAD_MCP_*` environment variables, or a `freecad_mcp.json` next to the package
(or at `FREECAD_MCP_CONFIG`). The environment wins.

| Setting | Env var | Default | Notes |
|---|---|---|---|
| `exe_path` | `FREECAD_MCP_EXE` | find it | FreeCAD's executable. |
| `mode` | `FREECAD_MCP_MODE` | `auto` | `auto`, `gui` or `headless`. |
| `auto_launch` | `FREECAD_MCP_AUTO_LAUNCH` | `true` | Start FreeCAD when none is running. |
| `startup_timeout` | `FREECAD_MCP_STARTUP_TIMEOUT` | `180` | Seconds. |
| `call_timeout` | `FREECAD_MCP_CALL_TIMEOUT` | `300` | Seconds until a call reports `TASK_RUNNING`. |
| `default_unit` | `FREECAD_MCP_DEFAULT_UNIT` | `mm` | |
| `allow_execute_python` | `FREECAD_MCP_ALLOW_EXEC` | `true` | **Set false for shared setups**: it runs any code. |
| `max_entities` | `FREECAD_MCP_MAX_ENTITIES` | `2000` | Longest face or edge list. |
| `precision` | `FREECAD_MCP_PRECISION` | `6` | Decimals in results. |
| `parts_library` | `FREECAD_MCP_PARTS_LIBRARY` | none | Folder for `browse_parts_library`. |
| `gmsh_path` | `FREECAD_MCP_GMSH` | FreeCAD's | Gmsh for FEM; the built-in Netgen is used when it cannot start. |
| `state_dir` | `FREECAD_MCP_STATE_DIR` | user data folder | Plan checkpoints. |
| `log_level`, `log_file` | `FREECAD_MCP_LOG_LEVEL`, `FREECAD_MCP_LOG_FILE` | `INFO` | Logs go to a file, never to stdout. |
| `memory_guard` | `FREECAD_MCP_MEMORY_GUARD` | `true` | Close idle, saved documents when memory is low. |
| `memory_min_free_mb` | `FREECAD_MCP_MEMORY_MIN_FREE_MB` | `1024` | What counts as low, |
| `memory_min_free_percent` | `FREECAD_MCP_MEMORY_MIN_FREE_PERCENT` | `10` | also as a share of RAM. |
| `memory_critical_free_mb` | `FREECAD_MCP_MEMORY_CRITICAL_FREE_MB` | `384` | Below this, loading more is refused (`MEMORY_LOW`). |
| `memory_save_policy` | `FREECAD_MCP_MEMORY_SAVE_POLICY` | `ask` | Unsaved documents: `ask`, `auto` or `never`. |
| `memory_lease_seconds` | `FREECAD_MCP_MEMORY_LEASE_SECONDS` | `900` | Documents another agent used this recently stay open. |
| `memory_max_open_documents` | `FREECAD_MCP_MEMORY_MAX_OPEN_DOCUMENTS` | `0` | Close idle ones above this count (0 = off). |

---

## Development

```bash
uv sync                                   # runtime and dev tools
uv run pytest                             # offline; live tests are skipped
uv run ruff check . && uv run ruff format --check .
uv run python scripts/gen_tool_docs.py    # after changing a tool
uv run python scripts/gen_skill_refs.py   # after changing a plan op
```

Live tests start their own FreeCAD. Point them at a throwaway profile, never your own:

```bash
FREECAD_MCP_LIVE=1 FREECAD_MCP_TEST_PROFILE=/tmp/fc-profile uv run pytest -m live
FREECAD_MCP_MODE=gui   # in the environment as well: the same tests in a window
```

[AGENTS.md](AGENTS.md) has the layout, the rules that must hold and how to add a tool, an op or a
skill. CI runs the offline suite and the installer on Windows and Linux (macOS on request), and the
live tests in a headless FreeCAD on Linux.

---

## Known limitations

- **FreeCAD has no such feature:** path mates, cams other than a round eccentric, vents, freeform
  surfaces, internal helical gears, ray tracing, and 3D surfacing or turning in CAM. These return
  `UNSUPPORTED_CAPABILITY`. The full list with reasons is in
  [docs/capability-matrix.md](docs/capability-matrix.md).
- **Proprietary CAD files** (SolidWorks, CATIA, NX and others) cannot be opened. Export STEP there.
- **Only FreeCAD 26.3 on Windows is live-verified, with and without a window.** CI also runs 26.3 and
  1.1.3 on Linux, headless and without add-ons. On other releases and systems the code is tested offline.
- **Someone at the window can get in the way.** An open task dialog blocks changes; the error says so.
- **A plan is not rolled back when a step fails.** Finished steps stay, and the run resumes after the fix.
- **Post processors differ.** Some of FreeCAD's write no program end or fail on current releases;
  `cam_job` warns. See the [live test report](docs/live-test-report.md).
- **FEM is linear**, with bonded contact between touching bodies. Results are for a first look, not a
  certificate.

## License

[GPL-3.0](LICENSE). Copyright (c) 2026 Avishake Adhikary. Third-party credits are in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Design: [design-language](https://github.com/AvishakeAdhikary/design-language) by Avishake Adhikary,
CC BY 4.0.
