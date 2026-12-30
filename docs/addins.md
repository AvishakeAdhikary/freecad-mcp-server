# FreeCAD add-ons

Two kinds matter here.

## The FreeCAD MCP add-on

A small add-on in FreeCAD's `Mod` folder that starts the bridge when FreeCAD opens, so the server can
work in the window you already use. The installer puts it there; by hand:

```bash
uv run freecad-mcp addon install
uv run freecad-mcp addon uninstall
```

It loads the code of this package and nothing else. The bridge listens on this computer only and wants
a token that is stored in your user folder. Without the add-on, the server starts its own FreeCAD.

## Community add-ons

| Add-on | Tested | Unlocks |
|---|---|---|
| [SheetMetal](https://github.com/shaise/FreeCAD_SheetMetal) | 0.8.32 | Every [sheet-metal](sheet-metal.md) feature except tab and slot |
| [Fasteners](https://github.com/shaise/FreeCAD_FastenersWB) | 0.6.10 | The `fastener` op and `browse_fasteners` |

Both are third-party code. **The server never installs them by itself.** A feature that needs one
returns `REQUIRES_ADDON`, and the agent is told to ask you first.

* `add_addin("sheetmetal")` downloads it from FreeCAD's official catalogue. The features work at once;
  the add-on's own toolbar appears at the next start.
* `get_freecad_info` lists what is installed, with versions.
* `remove_addin("sheetmetal")` switches it off from the next start. `unregister=true` also deletes its
  files, and is refused for a git checkout, which may hold your own work.
* In a plan: `{id: Sheet_Metal_Addin, op: addin, name: sheetmetal}`.

An update of an add-on can change how it behaves. If a feature stops working after one, compare its
version with the table.
