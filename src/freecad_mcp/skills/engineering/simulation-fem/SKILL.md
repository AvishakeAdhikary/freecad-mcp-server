---
name: simulation-fem
description: Check FreeCAD parts and assemblies with finite element analysis in one call - stress and deflection under force, pressure, torque or gravity, natural frequencies, buckling and heat - with a mesh check, a safety factor and a picture. Use for strength, stiffness, vibration, buckling and thermal questions about a model.
---

# Simulation (FEM)

## Routing (strict, in this order)

1. **`execute_cad_plan`** when the part is being built or changed: a `fem` op at the end of the
   plan models and analyses it in one call.
2. **`run_batch`** for several `fem_analysis` runs on the open model: load cases, or the same
   case with a finer mesh.
3. **A single typed tool**: one `fem_analysis` run, or `action="results"` for another picture.
4. **`execute_python`, last resort**: a solver feature no option reaches. State the gap first.

## Inputs to confirm

An analysis answers the question its loads and supports describe. Ask, never assume:

* the loads: size, direction, and where they act; dynamic or shock factors;
* how the part is held: bolted face, bearing, weld;
* the material, or its Young's modulus, Poisson's ratio, density and yield strength;
* the limit: safety factor, largest deflection, lowest frequency.

## Loads

| Type | Fields |
|---|---|
| `force` | `faces`, `value` in N (total over the faces), `direction` (default into the face) |
| `pressure` | `faces`, `value` in MPa, positive pushes |
| `torque` | `faces`, `value` in N m, `axis`, `point` (default the round face's own axis) |
| `displacement` | `faces`, `x`, `y`, `z`: 0 holds a direction, a missing one stays free |
| `gravity` | `value` in g (default 1), `direction` (default `-z`) |
| `centrifugal` | `rpm`, `axis`, `point` |
| `temperature`, `convection`, `heat_flux` | thermal: C; W/m2K with `ambient`; W/m2 |

A direction is `[x, y, z]` or a word such as `-z`. Faces are selectors (`{select: top}`) or numbers;
in an assembly, `[{"component": "Shaft_1", "index": 3}]`.

## Example: a cantilever, modelled and checked in one call

```yaml
document: {type: part, mode: new, name: Shelf_Arm}
units: mm
parameters: {length: 200, width: 20, height: 10}
features:
  - {id: Arm_Sketch, op: sketch, plane: top, entities: [{type: rectangle, x1: 0, y1: 0, x2: $length, y2: $width}]}
  - {id: Arm, op: extrude, profile: Arm_Sketch, depth: $height}
  - {id: Arm_Material, op: material, material: Steel-S235JR}
  - id: Tip_Load
    op: fem
    fixed: {of: Arm, select: left}
    loads: [{type: force, faces: {of: Arm, select: right}, value: 200, direction: -z}]
```

On an open model, two mesh sizes in one round trip show whether the result holds:

```json
[{"tool": "fem_analysis", "args": {"fixed": {"select": "left"}, "loads": [{"type": "force", "faces": {"select": "right"}, "value": 200, "direction": "-z"}]}},
 {"tool": "fem_analysis", "args": {"fixed": {"select": "left"}, "loads": [{"type": "force", "faces": {"select": "right"}, "value": 200, "direction": "-z"}], "mesh_size": 3, "show": "von_mises"}}]
```

## Reading the result

* Compare the peak stress with the yield strength (`safety_factor`) and the largest displacement
  with the user's limit. Say where the peak is.
* **Check it against a hand formula** when one exists (a cantilever: `F L^3 / (3 E I)`). A factor
  of ten off means a wrong unit, load or support.
* **Check the mesh.** Halve `mesh_size`, or `refine` the critical faces. A peak that keeps growing
  sits at a sharp corner or a support edge and is not a real stress; judge the stress a little away
  from it, or model the fillet.
* `frequency` gives natural frequencies in Hz: compare them with the excitation. `buckling` gives
  load factors: below 1 the part buckles under the given load, and real parts buckle earlier.

## Limits to state in the report

The analysis is linear: small deflections, no plasticity, no friction or opening gaps, and touching
bodies in an assembly are bonded. It does not cover fatigue, impact, welds or bolt preload.
It supports an engineering judgement; it does not replace approval by a responsible engineer.

## Practicalities

* It needs CalculiX, which FreeCAD ships. `get_freecad_info` shows whether it is available.
* A coarse first look takes seconds. Thin walls and small fillets need `refine`, not a tiny
  `mesh_size` everywhere: `time_limit` stops a run that is too fine.
* `action="delete"` removes the study from the model before release.

## Hand-offs

Geometry changes: `part-design`, `weldment-frames`. Joints and interference:
`assembly-integration`. Pass or fail against written criteria: `quality-validation`.

## Last resort

`execute_python` only for a solver feature no option reaches (contact, plasticity); name the gap
first and report exactly what ran. It has no checkpoint or resume.
