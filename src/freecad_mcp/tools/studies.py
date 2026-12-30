"""Analysis and machining: finite elements and CAM."""

from __future__ import annotations

from typing import Any

from ..bridge.client import Operations
from ..runtime import CONVERTER, SESSION, faces_argument, tool

fem = Operations(SESSION, "fem")
cam = Operations(SESSION, "cam")


def _items(items, unit) -> list | None:
    """A list of objects whose ``faces`` or ``edges`` may be selectors."""
    return [_item(item, unit) if isinstance(item, dict) else item for item in items] if items else None


def _item(item: dict, unit) -> dict:
    return {
        k: faces_argument(v, unit, k) if k in ("faces", "edges") and v is not None else v
        for k, v in item.items()
    }


@tool()
def fem_analysis(
    action: str = "run",
    analysis: str = "static",
    fixed: Any = None,
    loads: list[dict[str, Any]] | None = None,
    material: Any = None,
    mesh_size: float | None = None,
    refine: list[dict[str, Any]] | None = None,
    modes: int = 6,
    report_faces: Any = None,
    show: str | None = None,
    view: Any = "isometric",
    mode: int = 1,
    output_path: str | None = None,
    name: str = "Analysis",
    time_limit: float = 240.0,
    unit: str | None = None,
):
    """Finite element analysis in one call: supports, loads, mesh, solution and results. Linear;
    touching bodies are bonded. Faces are numbers, a selector such as ``{"select": "top"}``, or in an
    assembly ``[{"component": "Shaft-1", "index": 3}]``.

    Args:
        action: ``run``, ``results`` (read or picture the last run again) or ``delete``.
        analysis: ``static``, ``frequency``, ``buckling`` or ``thermal``.
        fixed: Faces that cannot move.
        loads: ``{"type", "faces", ...}``: force (value N, direction), pressure (value MPa), torque
            (value N m, axis, point), displacement (x, y, z; 0 holds), gravity (value in g, direction),
            centrifugal (rpm, axis, point), temperature (value C), convection (value W/m2K, ambient),
            heat_flux (value W/m2). A direction is ``[x, y, z]`` or ``"-z"``.
        material: Default the part's own. A name, or numbers: youngs_modulus, yield_strength (MPa),
            poisson_ratio, density (kg/m3), thermal_conductivity, thermal_expansion, specific_heat.
        mesh_size: Element size; the default suits a first look. Halve it to see if the result holds.
        refine: ``{"faces", "size"}``: smaller elements there.
        modes: How many frequencies or buckling factors.
        report_faces: Faces to report on separately.
        show: Return a picture of ``von_mises``, ``displacement``, ``principal`` or ``temperature``.
        mode: The vibration or buckling shape in the picture.
        time_limit: Seconds for mesh and solver.
    """
    data = fem.fem_analysis(
        SESSION, action, analysis=analysis, fixed=faces_argument(fixed, unit), loads=_items(loads, unit), material=material,
        mesh_size=mesh_size, refine=_items(refine, unit), modes=modes, report_faces=faces_argument(report_faces, unit),
        show=show, view=view, mode=mode, output_path=output_path, name=name, time_limit=time_limit, unit=unit,
        converter=CONVERTER,
    )  # fmt: skip
    if action == "delete":
        return f"Deleted {data['deleted']}.", data
    return f"{data['analysis']} analysis '{data['name']}': {data['mesh']['elements']} elements.", data


@tool()
def cam_job(
    action: str = "create",
    operations: list[dict[str, Any]] | None = None,
    tools: list[dict[str, Any]] | None = None,
    stock: dict[str, float] | None = None,
    material: str | None = None,
    side: str = "top",
    origin: str = "model",
    post: str = "grbl",
    output_path: str | None = None,
    inches: bool = False,
    max_speed: float = 24000.0,
    show: str | None = None,
    view: Any = "isometric",
    picture_path: str | None = None,
    name: str = "Job",
    unit: str | None = None,
):
    """Machine a part in one call: stock, tools, operations and G-code. The tool paths are run
    against the stock, so the answer says if a tool cuts into the part and what is left standing.

    Args:
        action: ``create`` (replaces a job of that name), ``results`` (check, picture or export again) or ``delete``.
        operations: ``{"type", ...}`` in order: face, profile (faces optional; side, tabs), pocket and
            adaptive (faces: the floors), drill, tap, bore, thread_mill (faces optional: the holes),
            deburr and engrave (edges; engrave also sketch). Common: tool (number or name), step_down,
            start_z, final_z, extra_depth. All fields: ``describe_cad_ops(["cam"])``.
        tools: ``{"type", "diameter", ...}``: endmill, ballend, bullnose, chamfer, vbit, drill, tap,
            thread_mill; speed (rpm), feed and plunge (per minute) are estimated from material if left out.
        stock: ``margin``, ``top``, ``bottom``; or ``length``, ``width``, ``height``; or ``diameter``, ``height``.
        material: aluminium, brass, steel, stainless, plastic or wood.
        side: The side of the part facing the spindle.
        origin: Program zero: ``model``, ``stock_corner``, ``stock_center`` (both on top) or ``bottom_corner``.
        post: grbl, linuxcnc, mach3_mach4, fanuc, marlin, ... for the file at output_path.
        max_speed: Fastest spindle speed (rpm).
        show: Return a picture of the tool ``path`` or the machined ``result``.
    """
    data = cam.cam_job(
        SESSION, action, operations=_items(operations, unit), tools=tools, stock=stock, material=material, side=side,
        origin=origin, post=post, output_path=output_path, inches=inches, max_speed=max_speed, show=show, view=view,
        picture_path=picture_path, name=name, unit=unit, converter=CONVERTER,
    )  # fmt: skip
    if action == "delete":
        return f"Deleted {data['deleted']}.", data
    return (
        f"CAM job '{data['name']}': {len(data['operations'])} operation(s), about {data['minutes']} min.",
        data,
    )
