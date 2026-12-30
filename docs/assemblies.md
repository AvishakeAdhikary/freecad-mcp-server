# Assemblies

Assemblies use FreeCAD's Assembly workbench: components are links to part files, and mates are
Assembly joints. You can go on working with them in the window.

## One plan places and mates

```yaml
document: {type: assembly, mode: new, name: Pin_Joint}
units: mm
features:
  - {id: Plate_1, op: component, file: "C:/Work/Plate.FCStd", fixed: true}
  - {id: Pin_1, op: component, file: "C:/Work/Pin.FCStd", position: [40, 30, 60]}
  - {id: Pin_In_Bore, op: mate, type: concentric, entities: [{of: Pin_1, type: cylindrical}, {of: Plate_1, type: cylindrical}]}
  - {id: Pin_Seated, op: mate, type: coincident, alignment: anti_aligned, entities: [{of: Pin_1, select: bottom}, {of: Plate_1, select: top}]}
```

Fix one component. Every other one gets a rough `position` near its seat, and mates locate it. Mate
faces are picked by meaning, **in the part's own coordinates**, so nothing has to be read first.

In a project, `file: "@plate"` refers to a part built in the same call.

## Mates

`add_mate(mate_type=..., entities=[...], options={...})`, or the `mate` op.

| Type | Entities | Options and values |
|---|---|---|
| `coincident`, `parallel`, `perpendicular` | two faces, edges or vertices | `alignment` |
| `concentric` | two round faces or edges | `alignment` |
| `tangent` | a cylindrical or spherical face and another face | |
| `distance`, `angle` | two | `distance` or `angle` (`value` in the tool), `flip` |
| `lock` | two | |
| `symmetric` | two | `plane` (required) |
| `width` | two slot faces, then two tab faces or one cylinder | `distance_from_end`, `percent_from_end`, `free` |
| `profile_center` | two flat faces | `offset`, `lock_rotation` |
| `hinge` | a concentric pair, a coincident pair, optionally an angle pair | `angle`, `min_angle`, `max_angle` |
| `slot` | a pin and a slot face, in either order | |
| `gear` | two round faces | `ratio_numerator`, `ratio_denominator`, `reverse` |
| `rack_pinion` | the rack's edge or face, then the pinion | `pitch_diameter`, `reverse` |
| `screw` | two round faces | `revolution_value`, `reverse` |
| `linear_coupler` | two | `ratio_numerator`, `ratio_denominator`, `reverse` |
| `universal_joint` | two round faces | |
| `cam` | the round cam face, then the follower | |

`alignment` is `closest` (default), `aligned` or `anti_aligned`. The answer says where both components
ended up. A mate that cannot be solved is removed again and reported as `MATE_ERROR`.

Not available: a `path` mate, because FreeCAD's solver has no joint that follows a curve, and cams
other than a round eccentric.

## Fasteners

With the [Fasteners add-on](addins.md), `browse_fasteners` finds the names and returns a ready op:

```yaml
- {id: Bolt_1, op: fastener, standard: ISO, category: Hex head, part: ISO 4017, size: M8, length: 40, position: [20, 20, 40]}
```

Mate it like any part: `concentric` with the hole, `coincident` under the head.

## Checks

`analyze_assembly(analysis_type=...)`:

| Type | Answers |
|---|---|
| `components`, `components_flat` | Placement, fixed or free, configuration; all levels |
| `mates` | Every mate, its entities and values |
| `mate_diagnostics` | Mates in error, redundant mates, and the motions each component still has |
| `faces`, `edges` | Of one `component`, numbered for `add_mate` |
| `interference` | Pairs that overlap, with the volume |
| `motion` | Drives one mate from `start` to `end`: positions per step, and collisions on request |

## Exploded views

`exploded_view` creates, lists, shows, collapses and edits them; the `explode` op makes one in a plan:

```yaml
- {id: Exploded, op: explode, steps: [{components: [Pin_1], direction: z, distance: 50}]}
```

A direction is a word (`x`, `-z`, `top`) or a face or edge. Exploded views belong to the assembly,
not to a configuration.

## Limits

* A mate or explode step made by hand in FreeCAD's window cannot be modified here. Delete it and add
  it again.
* A sub-assembly has no configurations. A component cannot be scaled.
* `body_as_part` and `save_body_as_part` write one body of a part to its own file.
