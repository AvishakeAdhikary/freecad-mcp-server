"""Colours, scene, decals and studio pictures."""

from __future__ import annotations

from typing import Any

from ..bridge.client import Operations
from ..runtime import CONVERTER, SESSION, tool

rendering = Operations(SESSION, "rendering")


@tool()
def appearance(
    action: str,
    target: str = "part",
    index: int | None = None,
    name: str | None = None,
    color: Any = None,
    transparency: float = 0.0,
    material: str | None = None,
):
    """Colour a part, or make it look like a material.

    Args:
        action: ``apply`` (``color`` or ``material``), ``read``, ``remove``, ``copy``, ``paste`` or
            ``list_materials``.
        target: ``part``, ``face`` or ``body`` (``index``), ``feature`` or ``component`` (``name``).
        color: ``"#rrggbb"`` or ``[r, g, b]``, 0-255.
        transparency: 0 to 1.
        material: Only the look; ``set_material`` also gives it the density.
    """
    data = rendering.appearance(
        SESSION,
        action,
        target=target,
        index=index,
        name=name,
        color=color,
        transparency=transparency,
        material=material,
    )
    return f"appearance {data['action']}.", data


@tool()
def scene(
    element: str,
    action: str,
    name: str | None = None,
    new_name: str | None = None,
    settings: dict[str, Any] | None = None,
    file_path: str | None = None,
    unit: str | None = None,
):
    """Background, lights, cameras and display states, used by ``render`` and ``get_view``.

    Args:
        element: ``scene`` (read, update, reset), ``light`` (list, add, delete), ``camera`` (list, add,
            update, delete) or ``display_state`` (list, create, apply, delete, rename).
        action: One of those.
        name: The light, camera or display state.
        settings: scene: background_type (none, plain, graduated, image), background_top_color,
            background_bottom_color, background_image, floor, floor_offset, floor_color, floor_shadows.
            light: type (ambient, directional, point, spot), color, position, target, direction,
            intensity, cone_angle, shadows. camera: type (perspective, parallel), position, target,
            field_of_view, height.
        file_path: Not supported by FreeCAD (scene files).
    """
    data = rendering.scene(
        SESSION, element, action, name=name, new_name=new_name, settings=settings, file_path=file_path, unit=unit,
        converter=CONVERTER,
    )  # fmt: skip
    return f"{data['element']} {data['action']}.", data


@tool()
def decal(
    action: str,
    decal_id: int | None = None,
    image: str | None = None,
    face_indices: list[int] | None = None,
    settings: dict[str, Any] | None = None,
    unit: str | None = None,
):
    """Put images on flat faces.

    Args:
        action: ``create`` (``image``, ``face_indices``), ``list``, ``read``, ``update`` or ``delete``.
        image: PNG or JPEG file.
        settings: width, height, x, y (from the face's centre), rotation, hidden.
    """
    data = rendering.decal(
        SESSION, action, decal_id=decal_id, image=image, face_indices=face_indices, settings=settings, unit=unit,
        converter=CONVERTER,
    )  # fmt: skip
    return f"decal {data['action']}.", data


@tool()
def render(
    action: str = "preview",
    settings: dict[str, Any] | None = None,
    output_path: str | None = None,
    width: int = 0,
    height: int = 0,
):
    """A studio picture with perspective, lights, shadows and a floor, for presentations. To look
    at the model yourself, ``get_view`` is quicker.

    Args:
        action: ``preview`` (returns a small picture), ``final`` (writes ``output_path``),
            ``configure`` or ``get_settings``.
        settings: width, height, quality (good, better, best, maximum), view or camera, field_of_view,
            edges.
    """
    data = rendering.render(
        SESSION,
        action,
        settings=settings,
        output_path=output_path,
        width=width,
        height=height,
        converter=CONVERTER,
    )
    return (f"Saved {data['path']}." if "path" in data else f"render {data['action']}."), data
