---
name: cad-administration
description: Administer the FreeCAD automation environment. Use for server health (doctor), the bridge to an open FreeCAD window, memory and open-document management, add-ons, approved macros, units and settings, and narrowly scoped API gaps.
---

# CAD administration

## Routing (strict, in this order)

1. **`execute_cad_plan`**: any modeling, even during admin work. A `macro` op runs an
   approved macro as a checkpointed plan step.
2. **`run_batch`**: status checks chained in one call (info, documents, memory).
3. **A single typed tool**: one isolated admin action.
4. **`execute_python`, last resort**: a narrowly defined API gap. State it first.

## Health and installation

* `get_freecad_info`: version, what this installation can do (sheet metal, fasteners, FEM,
  CAM), its add-ons and this server's settings.
* From a shell, `freecad-mcp doctor` (or `--offline`) checks the FreeCAD install, the bridge
  add-on, the environment, the registered MCP clients and memory.
* `freecad-mcp install` / `uninstall` registers or removes the server for each client
  (global, project or local scope). Re-running the installer updates it in place.

## Window or headless

* `connect_freecad` joins a running FreeCAD that has the FreeCAD MCP add-on, so the user watches the
  work in their own window. Otherwise it starts FreeCAD: with a window if there is a screen,
  else without. `FREECAD_MCP_MODE` (`auto`, `gui`, `headless`) forces one.
* A FreeCAD that was open before the add-on was installed must be restarted once (the user saves
  first).
* `TASK_RUNNING` means FreeCAD is still calculating: check the model later, never repeat the call.
  `TIMEOUT` means it had not started, often because a dialog is open in FreeCAD.

## Memory and open documents

* The server watches free RAM and commit before every call. When memory is low, it
  closes **idle, saved** documents least recently used first. It never closes:
  * the active document;
  * pinned documents;
  * documents referenced by an open assembly or drawing;
  * documents another agent used recently.
* `manage_memory(action="status")`: the memory figures, thresholds and every open
  document with why it is kept.
* Unsaved documents are never closed silently. They come back in
  `state.memory.needs_confirmation`. **Ask the user**, then call
  `manage_memory(action="release", save=[approved titles])`. Use `dry_run: true` to
  preview.
* `manage_memory(action="pin", documents=[...])` / `unpin` protects a document that a
  workflow still needs.
* Settings (environment): `FREECAD_MCP_MEMORY_MIN_FREE_MB`, `..._CRITICAL_FREE_MB`,
  `..._SAVE_POLICY` (`ask`, `auto` or `never`), `..._MAX_OPEN_DOCUMENTS`. Below the critical
  level, heavy operations are refused with `MEMORY_LOW` so neither FreeCAD nor the OS
  crashes.

## Shared sessions

Several agents or sub-agents may drive one FreeCAD:

* plans run one at a time per server;
* each server process records which documents it is using, so another agent's memory
  guard leaves them open;
* coordinate through file paths and document names, never through the active window.

## Add-ons, macros and settings

* `add_addin("sheetmetal")` and `add_addin("fasteners")` unlock sheet metal and standard fasteners;
  other names come from FreeCAD's official catalog. This downloads third-party code into the
  user's FreeCAD, so **ask first**. Both work without a restart.
* `remove_addin` switches an add-on off from the next start; `unregister: true` also deletes it.
* `run_macro(file_path, procedure)`, or the `macro` plan op, only for a reviewed
  macro the user names. Confirm the file and procedure. A macro can touch more
  than the active document.
* `set_units` changes the document units. Do not change global preferences or overwrite
  files without explicit authorization.

## Status in one call

```json
[{"tool": "get_freecad_info", "args": {}},
 {"tool": "list_documents", "args": {}},
 {"tool": "manage_memory", "args": {"action": "status"}}]
```

## Hand-offs

Modeling and documents belong to the engineering and documentation skills; this role keeps
the environment healthy for them.

## Last resort

`execute_python` only for a narrowly defined API gap no tool, op or macro covers; name the gap first and report exactly what
ran. It has no checkpoint or resume.
