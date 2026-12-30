"""Connects this FreeCAD window to the FreeCAD MCP server.

The add-on holds no CAD code. It loads the installed ``freecad_mcp`` package from the folder
that ``freecad-mcp install`` wrote to ``server_location.json``, so both ends always run the
same version, and starts its bridge on a random localhost port with a private token.
"""

import importlib
import importlib.util
import json
import os
import sys

import FreeCAD
import FreeCADGui

LOCATION = os.path.join(os.path.dirname(os.path.abspath(__file__)), "server_location.json")
ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", "FreeCADMCP.svg")
SETTINGS = "User parameter:BaseApp/Preferences/Mod/FreeCADMCP"
COMMAND = "FreeCADMCP_Bridge"
COMMENT = "FreeCADMCP_Comment"


def package_folder():
    """The server's package: from the server that started FreeCAD, else from the installer."""
    folder = os.environ.get("FREECAD_MCP_PACKAGE")
    if not folder:
        with open(LOCATION, encoding="utf-8") as handle:
            folder = json.load(handle)["package"]
    if not os.path.isfile(os.path.join(folder, "__init__.py")):
        raise FileNotFoundError(f"{folder} is gone. Run 'freecad-mcp install' again.")
    return folder


def host():
    """``freecad_mcp.cad.host``, loaded by file location so nothing else becomes importable."""
    if "freecad_mcp" not in sys.modules:
        folder = package_folder()
        spec = importlib.util.spec_from_file_location(
            "freecad_mcp", os.path.join(folder, "__init__.py"), submodule_search_locations=[folder]
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules["freecad_mcp"] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            del sys.modules["freecad_mcp"]
            raise
    return importlib.import_module("freecad_mcp.cad.host")


def running():
    return "freecad_mcp.cad.host" in sys.modules and host().running() is not None


def start():
    try:
        host().start()
    except Exception as exc:  # FreeCAD must open normally whatever happens here
        FreeCAD.Console.PrintError(f"The FreeCAD MCP bridge did not start: {exc}\n")


def stop():
    host().stop()
    FreeCAD.Console.PrintMessage("FreeCAD MCP bridge is stopped.\n")


class BridgeCommand:
    """Tools menu: agents may use this FreeCAD, or not. The choice is remembered."""

    def GetResources(self):
        return {
            "MenuText": "MCP bridge",
            "ToolTip": "Let AI agents on this computer use this FreeCAD through the FreeCAD MCP server",
            "Pixmap": ICON,
            "Checkable": running(),
        }

    def IsActive(self):
        return True

    def Activated(self, checked=0):
        turn_on = not running()
        FreeCAD.ParamGet(SETTINGS).SetBool("AutoStart", turn_on)
        if turn_on:
            start()
        else:
            stop()


class CommentCommand:
    """Right-click a face: tell the agent what should change there."""

    def GetResources(self):
        return {
            "MenuText": "Comment for the MCP agent...",
            "ToolTip": "Pin a review comment to the selected face, edge or object. Agents read it with review_comments",
            "Pixmap": ICON,
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        host()
        importlib.import_module("freecad_mcp.cad.comment_dialog").add()


class _Menu:
    def modifyMenuBar(self):
        return [{"append": name, "menuItem": "Std_DlgCustomize"} for name in (COMMAND, COMMENT)]

    def modifyContextMenu(self, recipient):
        return [{"append": COMMENT, "menuItem": "Std_ViewFitAll"}] if recipient == "View" else []


def setup():
    if os.environ.get("FREECAD_MCP_EXPORT_JOB"):
        return  # a helper process that only prints a sheet
    if hasattr(setup, "menu"):
        return  # installed, and named by the server that started FreeCAD: once is enough
    FreeCADGui.addCommand(COMMAND, BridgeCommand())
    FreeCADGui.addCommand(COMMENT, CommentCommand())
    if hasattr(FreeCADGui, "addWorkbenchManipulator"):
        setup.menu = _Menu()
        FreeCADGui.addWorkbenchManipulator(setup.menu)
    if os.environ.get("FREECAD_MCP_PACKAGE"):
        return  # the server that started FreeCAD starts the bridge itself
    if FreeCAD.ParamGet(SETTINGS).GetBool("AutoStart", True):
        from PySide import QtCore

        QtCore.QTimer.singleShot(500, start)
