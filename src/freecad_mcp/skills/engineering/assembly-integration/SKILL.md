---
name: assembly-integration
description: Assemble FreeCAD parts the way a design team does - one grounded component, every other part positioned by mates (concentric, coincident, distance, angle, gear, slot ...), standard fasteners mated into their holes, then interference, motion and mate checks and an exploded view. Use for assemblies, sub-assemblies, fastening, mechanisms, mate fixes and saving bodies as parts.
---

# Assembly integration

## Routing (strict, in this order)

1. **`execute_cad_plan`**: components, fasteners, mates and the explode in one plan. With
   parts still to model, one **project** builds the parts, then the assembly.
2. **`run_batch`**: `browse_fasteners`, the checks (`mate_diagnostics`, `interference`) and a
   picture, in one call.
3. **A single typed tool**: one isolated query or fix.
4. **`execute_python`, last resort**: an assembly API gap no tool reaches. State it first.

Plan and project syntax: `cad-plans` skill. Fields:
`describe_cad_ops(ops=["component", "fastener", "mate", "explode"])`.

## Principle: mates define the assembly, not coordinates

* **Ground exactly one component** (`fixed: true`), the base the others build on: frame,
  housing, base plate. Never fix a second one to "hold it in place".
* **Every other component floats.** Its `position` is only a drop point near its seat; mates
  then locate it.
* **Fully define each rigid part with mates**, usually three: a `concentric` (shaft or pin
  in bore), a `coincident` (seating face on face, `alignment: anti_aligned` for opposed
  faces) and one rotation lock (`coincident` or `parallel` of two flat faces, or `angle`).
  Leave a degree of freedom free only where the user wants motion (a hinge, a slide).
* Spacing comes from `distance` / `angle` mates, never from moving a component.
* Mechanisms use mechanical mates (`gear`, `rack_pinion`, `screw`, `slot`, `hinge`,
  `universal_joint`, `cam` with a round cam) and limits through `options`;
  `describe_cad_ops(ops=["mate"])` lists them. A path mate is not available.

## Inputs to confirm

* The parts (files or project documents), configurations and quantities.
* Which component is the base, and which interfaces are fixed or must move.
* The design intent of each interface (bore on shaft, face on face, offset, angle).
  Ask instead of guessing an interface.

## One plan places and mates

Mate faces are picked by meaning, in each part's **own** coordinates, so nothing has to be read
first: `{of: <component id>, type: cylindrical, radius: 5}`, `{of: Plate_1, select: top}`, or
`near: [x, y, z]` when several faces match.

```yaml
document: {type: assembly, mode: new, name: Pin_Joint}
units: mm
features:
  - {id: Base_Plate_1, op: component, file: "C:/Work/PJ/PJ-P0001_Base_Plate.FCStd", fixed: true}
  - {id: Pin_1, op: component, file: "C:/Work/PJ/PJ-P0002_Pin.FCStd", position: [40, 30, 60]}
  - {id: Pin_In_Bore, op: mate, type: concentric, entities: [{of: Pin_1, type: cylindrical, radius: 5}, {of: Base_Plate_1, type: cylindrical, near: [40, 30, 0]}]}
  - {id: Pin_Seated, op: mate, type: coincident, alignment: anti_aligned, entities: [{of: Pin_1, select: bottom}, {of: Base_Plate_1, select: top}]}
```

Mating components that are already in the assembly works the same way, with
`document: {mode: active}` and `component: "Pin_1"` (its tree name) instead of `of`.
When a selector is ambiguous, one `run_batch` with `get_view(focus="Pin_1", labels="faces")` or
`analyze_assembly(analysis_type="faces", component="Pin_1")` gives the numbers.

## Fasteners: from the library, mated like any part

Never model a bolt, nut, washer or pin. Fasteners need the `fasteners` add-on (ask, then
`add_addin("fasteners")`). `browse_fasteners` (standard -> category -> part -> size) returns a
ready `fastener` op. Drop it near its hole, then mate it: `concentric` shank to hole,
`coincident` underside of the head (or washer, nut) to the clamped face.

```yaml
- {id: Bolt_1, op: fastener, standard: ISO, category: Hex head, part: ISO 4017, size: M8, length: 40, position: [20, 20, 40]}
```

Other bought parts (bearings, motors) may be in the user's library: `browse_parts_library`.

## Validate (one run_batch)

```json
[{"tool": "analyze_assembly", "args": {"analysis_type": "mate_diagnostics"}},
 {"tool": "analyze_assembly", "args": {"analysis_type": "interference"}},
 {"tool": "get_view", "args": {"view": "isometric"}}]
```

* `mate_diagnostics`: every mate solved, no redundant one, and the free motions are the ones the
  user wants. A redundant mate is deleted or suppressed (`edit` op), never answered with more.
* `interference`: overlapping volumes between components. A thread in its nut or a press fit
  overlaps on purpose; report the pairs and let the user judge.
* `motion`: drives one mate through a range (`options: {mate, start, end, steps,
  check_interference}`) to prove a mechanism moves and clears.

A solved mate proves the constraint was accepted, not strength or tolerance.

## Presentation and derived parts

* `explode` (steps of `{components, direction, distance}`) only for a presentation or
  service sequence; it never replaces mates.
* `body_as_part` saves a multibody part's body as its own part.

## Rules

* Never overwrite source component files without approval.
* Assemblies are numbered `<CODE>-A0001_<Name>.FCStd` in `02_Assemblies/`, or follow the
  existing folder's convention.
* Several agents may share one FreeCAD: `manage_memory(action="pin")` an assembly you
  will come back to.

## Hand-offs

Missing parts: `part-design`. Drawings and the parts list: `drawing-release`. Strength of the
joined parts: `simulation-fem`. Acceptance: `quality-validation`.

## Last resort

`execute_python` only for an assembly API gap no tool or op reaches; name the gap first. It has
no checkpoint or resume.
