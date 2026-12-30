# Pictures

| Tool | For |
|---|---|
| `get_view` | Looking at the model while working. Quick and small. |
| `render` | A picture for people: perspective, lights, shadows, a floor. |
| `appearance`, `decal`, `scene` | What both of them show. |

All of it also works when FreeCAD runs without a window. Appearances, lights, cameras and display
states are stored in the document. The user's own FreeCAD display settings are never changed.

## `get_view`

* `view`: a direction by name or vector, a saved camera, or `standard` for four views in one picture.
  `current` is what the user sees, and needs the window.
* `labels`: `faces`, `edges` or `components` prints the numbers other tools take.
* `focus` zooms in on a feature or component; `only` and `hide` choose what is shown.
* `section` cuts the model open. `highlight` colours faces of a part.
* `style`: `shaded_edges`, `shaded`, `wireframe`, `hidden_line` or `xray`.

## `render`

| Action | Does |
|---|---|
| `preview` | Returns a small picture |
| `final` | Writes `output_path` |
| `configure`, `get_settings` | Stores or reads the defaults |

Settings: `width`, `height`, `quality` (`good`, `better`, `best`, `maximum`), `view` or `camera`,
`field_of_view`, `edges`. The call returns when the picture is finished.

```yaml
- {id: Paint, op: appearance, color: "#3366cc"}
- {id: Studio, op: scene, element: scene, settings: {background_type: plain, background_top_color: "#ffffff", floor: true}}
- {id: Hero_Shot, op: render, action: final, path: "C:/work/hero.png", width: 1920, height: 1080}
```

## `appearance`, `scene`, `decal`

* **appearance**: a colour with transparency, or the look of a material, on the part, a face, a body,
  a feature or a component. Copy, paste, read and remove. `set_material` gives a material with its
  density.
* **scene**: background (plain, graduated, image), floor, lights (ambient, directional, point, spot),
  cameras and display states.
* **decal**: a PNG or JPEG on a flat face, with size, position and rotation.

## Limits

There is no ray tracing: no reflections, no environment lighting and no scene files. Decals go on flat
faces only and take transparency from the PNG, not from a mask. For photorealistic pictures, export
GLTF or OBJ to a renderer.
