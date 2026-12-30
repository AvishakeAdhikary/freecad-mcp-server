"""FreeCAD add-ons: list, install from the official catalog, enable, disable, remove.

Add-ons live in ``<user data>/Mod/<name>``. FreeCAD skips one that holds a file named
``ADDON_DISABLED``. Nothing is ever installed as a side effect: an operation that needs a
missing add-on raises ``REQUIRES_ADDON`` and says how to get it.
"""

from __future__ import annotations

import importlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ElementTree
import zipfile

from ...util.result import ToolError
from ..session import app

CATALOG_URL = "https://addons.freecad.org/addon_catalog_cache.zip"
DISABLED = "ADDON_DISABLED"
#: Written into what this server installs, with the exact source.
RECORD = "FREECAD_MCP_INSTALL.json"
_LIMIT = 200 * 1024 * 1024  # bytes, unpacked
_CATALOG: dict = {}
#: Python packages under another import name.
_IMPORT_NAMES = {"pyyaml": "yaml", "pillow": "PIL", "beautifulsoup4": "bs4"}


def user_mod() -> str:
    return os.path.join(app().getUserAppDataDir(), "Mod")


def _key(text) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


# ---------------------------------------------------------------------------
# installed add-ons
# ---------------------------------------------------------------------------


def _package(folder: str) -> dict:
    """Name, version and dependencies from ``package.xml``, when there is one."""
    path = os.path.join(folder, "package.xml")
    if not os.path.isfile(path):
        return {}
    try:
        root = ElementTree.parse(path).getroot()
    except ElementTree.ParseError:
        return {}

    def text(tag: str) -> str | None:
        found = next((e for e in root if e.tag.rsplit("}", 1)[-1] == tag), None)
        return (found.text or "").strip() if found is not None else None

    depends = [
        (e.text or "").strip()
        for e in root.iter()
        if e.tag.rsplit("}", 1)[-1] == "depend"
        and e.get("type", "automatic") in ("python", "automatic")
        and e.get("optional") != "true"
    ]
    return {"title": text("name"), "version": text("version"), "depends": depends}


def list_addins(session=None) -> list[dict]:
    """Every add-on in the user's Mod folder."""
    root = user_mod()
    out = []
    for name in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        folder = os.path.join(root, name)
        if not os.path.isdir(folder) or name.startswith((".", "__")):
            continue
        package = _package(folder)
        out.append(
            {
                "name": name,
                "title": package.get("title") or name,
                "version": package.get("version"),
                "enabled": not os.path.exists(os.path.join(folder, DISABLED)),
                "loaded": folder in sys.path,
            }
        )
    return out


def capabilities(session=None) -> dict:
    """What this installation can do, probed instead of read off the version number."""
    from ..fem_mesh import gmsh_program

    gmsh = gmsh_program(getattr(getattr(session, "config", None), "gmsh_path", ""))
    installed = list_addins()
    enabled = {_key(e["name"]) for e in installed if e["enabled"]}
    return {
        "capabilities": {
            "window": bool(app().GuiUp),
            **{label: importlib.util.find_spec(module) is not None for label, module in _MODULES.items()},
            "fem_solver": _solver("ccx") is not None,
            "fem_mesher": "gmsh" if gmsh else "netgen",
            "sheet_metal": "sheetmetal" in enabled,
            "fasteners": "fasteners" in enabled,
        },
        "addins": installed,
    }


_MODULES = {
    "part_design": "PartDesign", "sketcher": "Sketcher", "assembly": "Assembly", "drawings": "TechDraw",
    "surfaces": "Surface", "cam": "Path", "fem": "Fem", "meshes": "Mesh", "bim": "nativeifc",
}  # fmt: skip


def _solver(name: str) -> str | None:
    """A solver program: next to FreeCAD, or on the search path."""
    beside = os.path.join(app().getHomePath(), "bin", name + (".exe" if os.name == "nt" else ""))
    return beside if os.path.isfile(beside) else shutil.which(name)


def _installed(identifier: str) -> dict | None:
    wanted = _key(identifier)
    for entry in list_addins():
        if wanted in (_key(entry["name"]), _key(entry["title"])):
            return entry
    return None


def require_addon(name: str, module: str, what: str):
    """Import ``module`` from add-on ``name``, or raise ``REQUIRES_ADDON``."""
    entry = _installed(name)
    if entry is None or not entry["enabled"]:
        state = "is not installed" if entry is None else "is disabled"
        raise ToolError(
            "REQUIRES_ADDON",
            f"{what} needs the FreeCAD add-on '{name}', which {state}.",
            hint=f"With the user's agreement call add_addin(identifier='{name}').",
            details={"addon": name},
        )
    _load(os.path.join(user_mod(), entry["name"]))
    try:
        return importlib.import_module(module)
    except Exception as exc:
        raise ToolError(
            "ADDON_FAILED",
            f"The add-on '{name}' (version {entry['version']}) could not be loaded: {exc}.",
            hint="Update it in FreeCAD's Addon Manager, then restart FreeCAD.",
        ) from exc


def _load(folder: str) -> bool:
    """Make an add-on importable now, as FreeCAD does at start. Tells whether it was new."""
    if folder in sys.path:
        return False
    sys.path.append(folder)
    start = os.path.join(folder, "Init.py")
    if os.path.isfile(start):
        with open(start, encoding="utf-8") as handle:
            source = handle.read()
        exec(
            compile(source, start, "exec"),
            {"__name__": "Init", "__file__": start, "FreeCAD": app(), "App": app()},
        )
    return True


# ---------------------------------------------------------------------------
# the catalog and installing
# ---------------------------------------------------------------------------


def _download(url: str, limit: int, timeout: float = 60.0) -> bytes:
    if not url.startswith("https://"):
        raise ToolError("INVALID_PARAMETER", "Add-ons are only downloaded over https.")
    request = urllib.request.Request(url, headers={"User-Agent": "freecad-addon-client"})
    for attempt in (1, 2, 3):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as reply:
                data = reply.read(limit + 1)
            if len(data) > limit:
                raise ToolError("ADDON_FAILED", "The download is larger than an add-on should be.")
            return data
        except OSError as exc:
            if attempt == 3:
                raise ToolError(
                    "NETWORK_ERROR",
                    f"Could not download {url}: {exc}.",
                    hint="Check the internet connection, or install the add-on in FreeCAD's Addon Manager.",
                ) from exc
            time.sleep(attempt)
    raise AssertionError("unreachable")


def catalog() -> dict:
    if not _CATALOG:
        with zipfile.ZipFile(io.BytesIO(_download(CATALOG_URL, 50 * 1024 * 1024))) as archive:
            _CATALOG.update(json.loads(archive.read(archive.namelist()[0])))
    return _CATALOG


def _catalog_entry(identifier: str) -> tuple[str, dict]:
    known = catalog()
    wanted = _key(identifier)
    name = next((n for n in known if _key(n) == wanted), None)
    if name is None:
        near = [n for n in known if wanted in _key(n) or _key(n) in wanted]
        raise ToolError(
            "ADDON_NOT_FOUND",
            f"There is no add-on named '{identifier}' in FreeCAD's catalog.",
            hint=f"Close matches: {', '.join(near[:8])}."
            if near
            else "Use the name the Addon Manager shows.",
        )
    fitting = [e for e in known[name] if _fits(e)]
    if not fitting:
        raise ToolError("ADDON_NOT_FOUND", f"No version of '{name}' supports this FreeCAD.")
    return name, fitting[0]


def _fits(entry: dict) -> bool:
    current = [int(v) for v in app().Version()[:2]]

    def version(value):
        if isinstance(value, dict):
            value = value.get("version_as_list")
        if isinstance(value, str):
            value = value.split(".")
        return [int(re.sub(r"\D", "", str(v)) or 0) for v in value[:2]] if value else None

    low, high = version(entry.get("freecad_min")), version(entry.get("freecad_max"))
    return (low is None or current >= low) and (high is None or current <= high)


def _source(entry: dict) -> str:
    """The archive to fetch: the exact revision the catalog lists, where the host allows it."""
    repository, revision = str(entry.get("repository") or "").removesuffix(".git"), entry.get("git_hash")
    if repository.startswith("https://github.com/") and revision:
        return f"{repository}/archive/{revision}.zip"
    if not entry.get("zip_url"):
        raise ToolError("ADDON_FAILED", "The catalog lists no download for this add-on.")
    return entry["zip_url"]


def _unpack(data: bytes, target: str) -> None:
    """Extract into ``target``, dropping the archive's top folder; nothing may leave it."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = [m for m in archive.infolist() if not m.is_dir()]
        if sum(m.file_size for m in members) > _LIMIT:
            raise ToolError("ADDON_FAILED", "The add-on unpacks to more than 200 MB.")
        root = os.path.realpath(target)
        for member in members:
            relative = member.filename.replace("\\", "/").split("/", 1)[-1]
            path = os.path.realpath(os.path.join(root, relative))
            if (
                os.path.commonpath([root, path]) != root
                or (member.external_attr >> 16) & 0o170000 == 0o120000
            ):
                raise ToolError("ADDON_FAILED", f"The archive holds an unsafe path: {member.filename!r}.")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with archive.open(member) as source, open(path, "wb") as out:
                shutil.copyfileobj(source, out)


def _move(source: str, target: str) -> None:
    """Rename a folder; on Windows a virus scanner can hold new files for a moment."""
    for _ in range(20):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            time.sleep(0.5)
    shutil.copytree(source, target)
    shutil.rmtree(source, ignore_errors=True)


def _install(identifier: str) -> dict:
    name, entry = _catalog_entry(identifier)
    url = _source(entry)
    data = _download(url, _LIMIT)
    root = user_mod()
    os.makedirs(root, exist_ok=True)
    folder = os.path.join(root, name)
    if os.path.exists(folder):
        raise ToolError("ADDON_FAILED", f"{folder} already exists.", hint="Remove it, or enable that add-on.")
    staging = tempfile.mkdtemp(prefix=".installing-", dir=root)
    try:
        _unpack(data, staging)
        with open(os.path.join(staging, RECORD), "w", encoding="utf-8") as handle:
            json.dump({"source": url, "tag": entry.get("git_tag"), "revision": entry.get("git_hash")}, handle)
        _move(staging, folder)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return {"name": name, "source": url, "tag": entry.get("git_tag"), "folder": folder}


def _missing_packages(folder: str) -> list[str]:
    """Declared dependencies that are neither importable nor a workbench or add-on."""
    present = {
        _key(n) for root in (user_mod(), os.path.join(app().getHomePath(), "Mod")) for n in _folders(root)
    }
    missing = []
    for name in _package(folder).get("depends", []):
        module = _IMPORT_NAMES.get(name.lower(), name.lower().replace("-", "_"))
        if name and _key(name) not in present and importlib.util.find_spec(module) is None:
            missing.append(name)
    return missing


def _folders(root: str) -> list[str]:
    return os.listdir(root) if os.path.isdir(root) else []


def _install_packages(names: list[str]) -> list[str]:
    """Install Python packages as FreeCAD's Addon Manager does. Returns those it could not.

    Only packages on FreeCAD's vetted list, in the listed version, go into FreeCAD's own
    folder for add-on packages; its Python installation stays untouched.
    """
    try:
        import addonmanager_utilities as manager
        from addonmanager_python_constraints import get_constraints

        vetted = get_constraints().constrained_versions()
        wanted = {
            n: vetted[manager.pep503_normalize(n)] for n in names if manager.pep503_normalize(n) in vetted
        }
        if not wanted:
            return names
        target = manager.get_pip_target_directory()
        os.makedirs(target, exist_ok=True)
        call = manager.create_pip_call(
            ["install", "--only-binary", ":all:", "--no-input", "--target", target]
            + ["--constraint", manager.resolve_constraints_location()]
            + [f"{n}=={v}" for n, v in wanted.items()]
        )
        subprocess.run(
            call,
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=300,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:
        app().Console.PrintWarning(f"FreeCAD MCP: installing {', '.join(names)} failed: {exc}\n")
        return names
    if target not in sys.path:
        sys.path.append(target)
    importlib.invalidate_caches()
    return [n for n in names if n not in wanted]


def add_addin(session, identifier: str, *, load_at_startup: bool | None = None) -> dict:
    """Enable an installed add-on, or install one from the official catalog, and load it."""
    entry = _installed(identifier)
    if entry is None:
        installed = _install(identifier)
        result, folder = "installed", installed["folder"]
    else:
        folder = os.path.join(user_mod(), entry["name"])
        installed = {"name": entry["name"]}
        result = "already_loaded" if entry["enabled"] and entry["loaded"] else "loaded"
    flag = os.path.join(folder, DISABLED)
    if os.path.exists(flag) and load_at_startup is not False:
        os.remove(flag)
        result = "enabled"
    _load(folder)
    importlib.invalidate_caches()
    if load_at_startup is False:
        with open(flag, "w", encoding="utf-8"):
            pass
    package = _package(folder)
    out = {
        "name": installed["name"],
        "title": package.get("title") or installed["name"],
        "version": package.get("version"),
        "result": result,
        "load_at_startup": not os.path.exists(flag),
    }
    if "source" in installed:
        out["source"] = installed["source"]
    missing = _missing_packages(folder)
    if missing:
        left = _install_packages(missing)
        added = [n for n in missing if n not in left]
        if added:
            out["installed_python_packages"] = added
        missing = left
    if missing:
        out["missing_python_packages"] = missing
        out["note"] = "Not on FreeCAD's vetted package list, or not reachable; some features need them."
    if app().GuiUp and result in ("installed", "enabled"):
        out["restart_needed"] = "Only for its toolbar and menus; the server can use it now."
    return out


def remove_addin(session, identifier: str, *, unregister: bool = False) -> dict:
    """Disable an add-on from the next start on; ``unregister`` deletes its folder."""
    entry = _installed(identifier)
    if entry is None:
        names = [e["name"] for e in list_addins()]
        raise ToolError(
            "ADDON_NOT_FOUND",
            f"'{identifier}' is not installed.",
            hint=f"Installed: {', '.join(names) or 'none'}.",
        )
    if _key(entry["name"]) == "freecadmcp":
        raise ToolError(
            "INVALID_PARAMETER",
            "That is this server's own add-on.",
            hint="Uninstall with freecad-mcp uninstall.",
        )
    folder = os.path.join(user_mod(), entry["name"])
    if unregister:
        if os.path.isdir(os.path.join(folder, ".git")) and not os.path.exists(os.path.join(folder, RECORD)):
            raise ToolError(
                "REQUIRES_USER_ACTION",
                f"'{entry['name']}' is a git checkout that may hold local changes, so it was not deleted.",
                hint="Remove it in FreeCAD's Addon Manager.",
                details={"folder": folder},
            )
        shutil.rmtree(folder)
        return {"name": entry["name"], "title": entry["title"], "result": "uninstalled", "folder": folder}
    with open(os.path.join(folder, DISABLED), "w", encoding="utf-8"):
        pass
    return {
        "name": entry["name"],
        "title": entry["title"],
        "result": "disabled",
        "note": "FreeCAD unloads it at its next start.",
    }
