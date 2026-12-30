"""Connection, installation report, units and add-ons."""

from __future__ import annotations

from ..bridge import launcher, protocol
from ..bridge.client import Operations
from ..config import Config
from ..runtime import CONFIG, CONVERTER, SESSION, tool
from ..util import units

addins = Operations(SESSION, "addins")

#: FreeCAD releases this server was tested on, and the oldest one it is written for.
VERIFIED = ("26.3",)
OLDEST = (1, 0)


def version_support(version: str) -> dict:
    """Whether this server was tested with a FreeCAD release."""
    numbers = tuple(int(n) for n in version.split(".")[:2] if n.isdigit())
    if any(version.startswith(f"{known}.") or version == known for known in VERIFIED):
        return {"level": "verified"}
    if numbers >= OLDEST:
        return {
            "level": "compatible",
            "message": f"FreeCAD {version} should work; tested: {', '.join(VERIFIED)}.",
        }
    return {
        "level": "unsupported",
        "message": f"FreeCAD {version} is older than 1.0, which this server needs.",
    }


def _connected(info: dict) -> dict:
    return {**info, "version_support": version_support(info.get("freecad_version", "0"))}


@tool(connect=False)
def connect_freecad(launch: bool = True):
    """Connect to FreeCAD, starting it if needed. Other tools connect by themselves, so call
    this only to warm up or to check the version.

    Args:
        launch: Start FreeCAD when none is running. False fails instead.
    """
    info = _connected(SESSION.ensure(launch=launch))
    message = f"Connected to FreeCAD {info['freecad_version']}" + (
        " (started it)" if info["launched"] else ""
    )
    message += " with a window." if info.get("gui") else " without a window."
    if "message" in info["version_support"]:
        message += f" {info['version_support']['message']}"
    return message, info


@tool(connect=False, read_only=True)
def get_freecad_info():
    """Report FreeCAD's version, its workbenches, solvers and add-ons, and this server's settings.

    ``capabilities`` says what this installation can do (sheet metal and fasteners need
    add-ons, FEM needs CalculiX). Works without starting FreeCAD, with less detail.
    """
    found = launcher.find_freecad(CONFIG.exe_path)
    changed = {k: v for k, v in CONFIG.to_dict().items() if v != getattr(Config, k, None)}
    data: dict = {"executable": str(found) if found else None, "settings_changed": changed}
    if not SESSION.connected() and protocol.discover(SESSION.root):
        SESSION.ensure(launch=False)
    if not SESSION.connected():
        others = [str(p) for p in launcher.candidates()]
        return ("FreeCAD is not running." if found else "FreeCAD was not found."), {
            **data,
            "installed": others,
        }
    data = {**data, **_connected(SESSION.app), **addins.capabilities(SESSION)}
    return f"FreeCAD {data['freecad_version']} ({data['version_support']['level']}).", data


@tool(connect=False)
def set_units(unit: str):
    """Set the length unit later calls use by default. Any tool takes its own ``unit`` too.

    Args:
        unit: ``mm`` (initially), ``cm``, ``m``, ``um``, ``in`` or ``ft``. Angles are always degrees.
    """
    resolved = units.parse_unit(unit)
    CONVERTER.default = resolved
    CONFIG.default_unit = resolved.value
    return f"Lengths are now in {resolved.value}.", {"unit": resolved.value}


@tool()
def add_addin(identifier: str, load_at_startup: bool | None = None):
    """Install a FreeCAD add-on from the official catalog, or enable one that is switched off.

    Only when the user agreed: it downloads third-party code. ``sheetmetal`` and
    ``fasteners`` unlock those features and work without a restart.

    Args:
        identifier: Add-on name or repository URL.
        load_at_startup: False installs it switched off.
    """
    data = addins.add_addin(SESSION, identifier, load_at_startup=load_at_startup, timeout=600.0)
    return f"Add-on {data.get('name', identifier)}: {data.get('result', 'ready')}.", data


@tool()
def remove_addin(identifier: str, unregister: bool = False):
    """Switch a FreeCAD add-on off, effective from the next start.

    Args:
        identifier: Add-on name, as ``get_freecad_info`` lists it.
        unregister: Also delete its files. Refused for a git checkout, which may hold local work.
    """
    data = addins.remove_addin(SESSION, identifier, unregister=unregister)
    return f"Add-on {data.get('name', identifier)}: {data.get('result', 'switched off')}.", data
