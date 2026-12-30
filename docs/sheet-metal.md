# Sheet metal

FreeCAD has no sheet metal of its own. These features use the community
[SheetMetal add-on](addins.md) (tested with 0.8.32). Without it they return `REQUIRES_ADDON`;
`tab_and_slot` works without it.

| Plan op | `sheet_metal_feature` type | Makes |
|---|---|---|
| `base_flange` | `base_flange` | A sheet from a closed outline, or bent walls from an open one. `thickness`, `bend_radius`, `k_factor` |
| `edge_flange` | `edge_flange` | A wall on an edge. `length`, `angle`, `position` |
| | `edge_flange_sketch`, `edge_flange_finish` | A wall with your own outline |
| `hem` | `hem` | `open`, `closed`, `tear_drop`, `rolled` or `double` |
| `sheet_metal` | `miter_flange` | A section carried around edges with mitred corners |
| `sheet_metal` | `swept_flange` | A section along edges |
| `sheet_metal` | `sketched_bend` | Bends along lines drawn on the sheet |
| `sheet_metal` | `tab_and_slot` | Tabs on one body, slots in the other |
| `sheet_metal` | `forming_tool` | Presses a tool part (dimple, louver) into a face |
| `sheet_metal` | `flat_pattern`, `fold` | Unfolds the part, and back |

## Example

```yaml
units: mm
parameters: {t: 1.5}
features:
  - {id: Blank_Sketch, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: 100, y2: 60}]}
  - {id: Sheet, op: base_flange, profile: Blank_Sketch, thickness: $t, bend_radius: 1.5}
  - {id: Side_Wall, op: edge_flange, edge: {of: Sheet, type: straight, near: [0, 30, 0]}, length: 20}
  - {id: Flat, op: sheet_metal, type: flat_pattern}
```

`export_document` then writes the unfolded outline and bend lines as DXF, and a drawing takes a
`flat_pattern` view with a `bend` table. A complete box is in
[sheet_metal_box.yaml](../examples/plans/sheet_metal_box.yaml).

## Good to know

* Bend positions: `material_inside`, `material_outside`, `bend_outside`, `centerline`, `bend_sharp`,
  `bend_tangent`.
* While a part is flat, features that need the bent shape return `PART_IS_FLATTENED`. `fold` first.
* There is no `vent` feature. Cut a sketch with the openings instead.
* Check `k_factor` with whoever bends the part; the default is 0.5.
