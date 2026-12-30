"""Documents: create, open, save, close, rebuild, export, configurations, properties."""

from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from pathlib import Path

from ...util.result import ToolError, one_of
from .. import selection, window
from ..references import rebuild
from ..session import ASSEMBLY, DRAWING, PART, TYPE_KEY, app, errors_in, gui, is_type, user_path

NATIVE = (".fcstd",)
#: Import and export formats: name -> (extension, how it is written).
EXPORT_FORMATS = {
    "STEP": (".step", "solid"),
    "IGES": (".iges", "solid"),
    "BREP": (".brep", "solid"),
    "GLTF": (".glb", "scene"),
    "STL": (".stl", "mesh"),
    "3MF": (".3mf", "mesh"),
    "OBJ": (".obj", "mesh"),
    "PLY": (".ply", "mesh"),
    "AMF": (".amf", "mesh"),
    "OFF": (".off", "mesh"),
    "PDF": (".pdf", "page"),
    "SVG": (".svg", "page"),
    "DXF": (".dxf", "flat"),
    "DWG": (".dwg", "flat"),
    "ASMT": (".asmt", "assembly"),
    "IFC": (".ifc", "ifc"),
    "FCSTD": (".FCStd", "native"),
    "JPG": (".jpg", "image"),
    "PNG": (".png", "image"),
}
_ALIASES = {"STP": "STEP", "IGS": "IGES", "JPEG": "JPG", "BRP": "BREP", "GLB": "GLTF"}
#: Undo steps to list.
_HISTORY = 20
_MESHES = (".stl", ".obj", ".ply", ".3mf", ".amf", ".off")
IMPORT_EXTENSIONS = (
    ".step",
    ".stp",
    ".iges",
    ".igs",
    ".brep",
    ".brp",
    ".dxf",
    ".svg",
    ".glb",
    ".gltf",
    ".ifc",
    *_MESHES,
)
_MESH_DEVIATION = 0.05  # mm between the mesh and the true surface


# ---------------------------------------------------------------------------
# state and lookup
# ---------------------------------------------------------------------------


def doc_state(session) -> dict:
    doc = app().ActiveDocument
    if doc is None or doc.Name == session.foreign:
        return {"document": None, "type": None, "active_sketch": None}
    sketch = session.open_sketch(doc)
    return {
        "document": doc.Label,
        "type": session.doc_type(doc),
        "path": path_of(doc) or None,
        "active_sketch": sketch.Label if sketch is not None else None,
    }


def user_documents() -> list:
    """Open documents, without the hidden temporary ones rehearsals use."""
    return [d for d in app().listDocuments().values() if not getattr(d, "Temporary", False)]


#: Folder of never-saved assemblies: FreeCAD can only link files from a document that has one.
_STAGING = Path(tempfile.gettempdir()) / "freecad-mcp-unsaved"


def path_of(doc) -> str:
    """The file a document was saved to; empty when the user has not saved it yet."""
    name = doc.FileName
    return "" if name and Path(name).parent.parent == _STAGING else name


def stage(doc) -> None:
    """Give a never-saved document a temporary file, so it may link to other files."""
    if doc.FileName:
        return
    folder = _STAGING / uuid.uuid4().hex
    folder.mkdir(parents=True)
    label = doc.Label
    doc.saveAs(str(folder / f"{doc.Name}.FCStd"))
    doc.Label = label


def _refresh_links(doc) -> bool:
    """Recompute relative link paths: FreeCAD keeps the ones that fit the previous folder."""
    changed = False
    for obj in doc.Objects:
        for name in obj.PropertiesList:
            if "XLink" not in obj.getTypeIdOfProperty(name):
                continue
            value = getattr(obj, name)
            if not value or all(o.Document is doc for o in _linked_objects(value)):
                continue
            setattr(obj, name, [] if isinstance(value, list) else None)
            setattr(obj, name, value)
            changed = True
    if changed:
        doc.recompute()
    return changed


def _linked_objects(value) -> list:
    if hasattr(value, "Document"):
        return [value]
    if isinstance(value, (list, tuple)):
        return [o for item in value for o in _linked_objects(item)]
    return []


def _unstage(file_name: str) -> None:
    if file_name and Path(file_name).parent.parent == _STAGING:
        shutil.rmtree(Path(file_name).parent, ignore_errors=True)


def _same_path(a: str, b: str) -> bool:
    return bool(a and b) and os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def open_native(path, **options):
    """Open a FreeCAD file with everything in it.

    FreeCAD loads a file that another one links to only in part: objects the link does not need
    are missing, and saving such a document silently does nothing.
    """
    settings = app().ParamGet("User parameter:BaseApp/Preferences/Document")
    had = settings.GetBool("NoPartialLoading", False)
    settings.SetBool("NoPartialLoading", True)
    try:
        return app().openDocument(str(path), **options)
    finally:
        if had:
            settings.SetBool("NoPartialLoading", True)
        else:
            settings.RemBool("NoPartialLoading")


def whole(doc):
    """``doc``, loaded again in full if FreeCAD had opened only a part of it."""
    if not getattr(doc, "Partial", False):
        return doc
    full = open_native(doc.FileName, hidden=True)
    full.UndoMode = 1
    _mark_saved(full)
    return full


def find_document(name: str):
    """An open document by title, file name, internal name or path."""
    found = _find_open(name)
    return whole(found) if found is not None else None


def _find_open(name: str):
    wanted = str(name).strip()
    docs = user_documents()
    for doc in docs:
        if _same_path(doc.FileName, wanted) or wanted in (doc.Label, doc.Name):
            return doc
    stem = Path(wanted).name.lower().removesuffix(".fcstd")
    return next(
        (d for d in docs if stem in (d.Label.lower(), Path(d.FileName).stem.lower() if d.FileName else "")),
        None,
    )


def is_dirty(doc) -> bool:
    """Unsaved changes. A headless FreeCAD keeps no flag, so changes are counted here."""
    window = gui()
    if window is not None:
        return bool(window.getDocument(doc.Name).Modified)
    return _SAVED.get(doc.Name) != _state_of(doc)


def _mark_saved(doc) -> None:
    _SAVED[doc.Name] = _state_of(doc)


_SAVED: dict[str, tuple] = {}
_CHANGES: dict[str, int] = {}


def _state_of(doc) -> tuple:
    return (_CHANGES.get(doc.Name, 0), len(doc.Objects))


def touch(doc) -> None:
    """Record that an operation changed ``doc`` (the headless modified flag)."""
    _CHANGES[doc.Name] = _CHANGES.get(doc.Name, 0) + 1


# ---------------------------------------------------------------------------
# lifecycle
# ---------------------------------------------------------------------------


def new_document(
    session,
    doc_type: str = "part",
    template_path=None,
    sheet_width: float = 420.0,
    sheet_height: float = 297.0,
) -> dict:
    kind = one_of(doc_type, "doc_type", {"part", "assembly", "drawing"}).upper()
    fc = app()
    if template_path and kind != DRAWING:
        source = _existing(template_path)
        doc = fc.newDocument(kind.capitalize())
        doc.mergeProject(str(source))
    else:
        doc = fc.newDocument(kind.capitalize())
    prepare(doc, kind)
    try:
        if kind == ASSEMBLY:
            from .assemblies import ensure_assembly

            ensure_assembly(doc)
        elif kind == DRAWING:
            from .sheets import new_page

            new_page(doc, template_path, sheet_width, sheet_height)
    except BaseException:  # leave no half-made document behind
        close(session, doc)
        raise
    doc.recompute()
    _mark_saved(doc)
    return {"document": doc.Label, "type": kind}


def prepare(doc, kind: str) -> None:
    doc.UndoMode = 1
    doc.Meta = {**doc.Meta, TYPE_KEY: kind}


def _existing(path_text: str) -> Path:
    path = user_path(path_text)
    if not path.is_file():
        raise ToolError("FILE_NOT_FOUND", f"No file at '{path}'.", hint="Give an absolute path that exists.")
    return path


def open_document(session, file_path: str, read_only=False, as_assembly=False, configuration=None) -> dict:
    fc = app()
    path = _existing(file_path)
    suffix = path.suffix.lower()
    already = find_document(str(path)) if suffix in NATIVE else None
    if already is not None:
        _BACKGROUND.discard(already.Name)
        session.activate(already)
        doc, route = already, "already open"
    elif suffix in NATIVE:
        before = set(fc.listDocuments())
        doc = open_native(path)
        route = "native"
        doc.UndoMode = 1
        for name in set(fc.listDocuments()) - before:
            _mark_saved(fc.getDocument(name))
            window.restored(fc.getDocument(name))
            if name != doc.Name:
                _BACKGROUND.add(name)
    elif suffix in IMPORT_EXTENSIONS:
        doc, route = _import(session, path, as_assembly)
    else:
        raise ToolError(
            "UNSUPPORTED_FORMAT",
            f"FreeCAD cannot open '{suffix}' files.",
            hint=f"It opens .FCStd and {', '.join(IMPORT_EXTENSIONS)}. Export STEP from the other CAD system.",
        )
    if configuration:
        set_configuration(session, configuration)
    out = {
        "document": doc.Label,
        "type": session.doc_type(doc),
        "path": path_of(doc) or None,
        "opened_via": route,
        "objects": len(doc.Objects),
    }
    if read_only:
        out["note"] = "FreeCAD has no read-only mode: nothing is written unless save_document is called."
    window.dress()
    problems = errors_in(doc)
    if problems:
        out["feature_errors"] = problems[:10]
    return out


def _import(session, path: Path, as_assembly: bool):
    fc = app()
    suffix = path.suffix.lower()
    doc = fc.newDocument(path.stem)
    doc.Label = path.stem
    prepare(doc, ASSEMBLY if as_assembly else PART)
    if suffix in (".step", ".stp", ".iges", ".igs", ".glb", ".gltf"):
        import Import

        Import.insert(str(path), doc.Name)
        route = "Import"
        if not as_assembly and suffix in (".step", ".stp", ".iges", ".igs"):
            route = _flatten_import(doc) or route
    elif suffix in (".brep", ".brp"):
        import Part

        Part.insert(str(path), doc.Name)
        route = "Part"
    elif suffix in _MESHES:
        import Mesh

        Mesh.insert(str(path), doc.Name)
        route = "Mesh"
    elif suffix == ".ifc":
        from importers import importIFC

        importIFC.insert(str(path), doc.Name)
        route = "IFC"
    elif suffix == ".dxf":
        import importDXF

        importDXF.insert(str(path), doc.Name)
        route = "DXF"
    else:
        import importSVG

        importSVG.insert(str(path), doc.Name)
        route = "SVG"
    doc.recompute()
    if not doc.Objects:
        fc.closeDocument(doc.Name)
        raise ToolError("IMPORT_FAILED", f"'{path.name}' contains nothing FreeCAD can import.")
    return doc, route


def _flatten_import(doc) -> str | None:
    """A structured STEP becomes one multi-body part: loose solids in place, no containers."""
    import Part

    if not any(is_type(o, "App::Part", "App::Link") for o in doc.Objects):
        return None
    shapes = []
    for obj in doc.Objects:
        if obj.InList and any(is_type(p, "App::Part") or is_type(p, "App::Link") for p in obj.InList):
            continue
        shape = Part.getShape(obj)
        if not shape.isNull():
            shapes += [(obj.Label, s) for s in (shape.Solids or [shape])]
    if not shapes:
        return None
    for obj in list(doc.Objects):
        if doc.getObject(obj.Name) is not None:
            doc.removeObject(obj.Name)
    for label, shape in shapes:
        feature = doc.addObject("Part::Feature", "Import")
        feature.Label = label
        feature.Shape = shape
    return "Import (assembly structure flattened into bodies)"


def save_document(session, file_path=None) -> dict:
    doc = session.active_doc()
    if file_path:
        path = user_path(file_path)
        if path.suffix.lower() not in NATIVE:
            if path.suffix:
                raise ToolError(
                    "UNSUPPORTED_FORMAT",
                    f"save_document writes .FCStd files, not '{path.suffix}'.",
                    hint="Use export_document for other formats.",
                )
            path = path.with_suffix(".FCStd")
        other = find_document(str(path))
        if other is not None and other is not doc and _same_path(other.FileName, str(path)):
            raise ToolError(
                "FILE_IN_USE",
                f"'{path}' is open as '{other.Label}'.",
                hint="Close that document or save elsewhere.",
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        doc.Label = path.stem
        _refresh_title(session, doc)
        staged = doc.FileName
        doc.saveAs(str(path))
        if staged and Path(staged).parent != path.parent and _refresh_links(doc):
            doc.save()
        _unstage(staged)
    elif path_of(doc):
        doc.save()
    else:
        raise ToolError("NO_FILE_PATH", f"'{doc.Label}' has never been saved.", hint="Pass file_path.")
    _mark_saved(doc)
    window = gui()
    if window is not None:
        window.getDocument(doc.Name).Modified = False
    return {"path": doc.FileName, "document": doc.Label, "bytes": Path(doc.FileName).stat().st_size}


#: Component files opened only because an assembly or drawing needs them.
_BACKGROUND: set[str] = set()


def _refresh_title(session, doc) -> None:
    if session.doc_type(doc) == DRAWING:
        from .sheets import fill_title_block

        fill_title_block(doc)
        doc.recompute()


def load_hidden(session, path: Path):
    """Open a file without a window, for a document that links to it."""
    before = set(app().listDocuments())
    active = app().ActiveDocument
    doc = open_native(path, hidden=True)
    doc.UndoMode = 1
    for name in set(app().listDocuments()) - before:
        _BACKGROUND.add(name)
        _mark_saved(app().getDocument(name))
    if active is not None:
        session.activate(active)
    return doc


def users_of(doc) -> list:
    """Other open documents that link into ``doc``."""
    return [d for d in user_documents() if d is not doc and doc in d.getDependentDocuments()]


def _close_unused(session) -> None:
    """Close background files nothing links to any more, unless they hold unsaved changes."""
    again = True
    while again:
        again = False
        for name in list(_BACKGROUND):
            doc = app().listDocuments().get(name)
            if doc is None:
                _BACKGROUND.discard(name)
            elif not users_of(doc) and not is_dirty(doc):
                close(session, doc)
                again = True


def close(session, doc) -> None:
    name = doc.Name
    _BACKGROUND.discard(name)
    session.forget(name)
    _SAVED.pop(name, None)
    _CHANGES.pop(name, None)
    staged = doc.FileName
    app().closeDocument(name)
    _unstage(staged)


def close_document(session, save: bool = False, close_all: bool = False) -> dict:
    docs = user_documents() if close_all else [session.active_doc()]
    if save:
        unsaved = [d.Label for d in docs if not path_of(d)]
        if unsaved:
            raise ToolError(
                "NO_FILE_PATH",
                f"Never saved, so there is no path to save to: {', '.join(unsaved)}.",
                hint="Call save_document(file_path=...) for each first. Nothing was closed.",
            )
        for doc in docs:
            session.activate(doc)
            save_document(session)
    names = [d.Label for d in docs]
    discarded = [d.Label for d in docs if is_dirty(d)]
    # Assemblies and drawings first: they hold links into the parts.
    kept = []
    order = {DRAWING: 0, ASSEMBLY: 1, PART: 2}
    for doc in sorted(docs, key=lambda d: order[session.doc_type(d)]):
        if users_of(doc):
            kept.append(f"{doc.Label} (used by {', '.join(u.Label for u in users_of(doc))})")
            _BACKGROUND.add(doc.Name)
        else:
            close(session, doc)
    _close_unused(session)
    out = {"closed": names if close_all else names[0], "count": len(names)}
    if discarded:
        out["discarded_unsaved_changes"] = discarded
    if kept:
        out["kept_loaded"] = kept  # closing them would empty the documents that link to them
    return out


def close_saved(session, path: str) -> dict:
    """Close a document that has nothing left to save. Used between the documents of a project."""
    doc = next((d for d in user_documents() if _same_path(d.FileName, path)), None)
    if doc is None or is_dirty(doc):
        return {"closed": False}
    if users_of(doc):
        _BACKGROUND.add(doc.Name)
    else:
        close(session, doc)
    _close_unused(session)
    return {"closed": True}


def inventory(session) -> list[dict]:
    """What the memory guard decides on: every open document and who links to it."""
    active = app().ActiveDocument
    return [
        {
            "name": d.Name,
            "title": d.Label,
            "path": path_of(d),
            "type": session.doc_type(d),
            "dirty": is_dirty(d),
            "active": d is active,
            "used_by": [u.Label for u in users_of(d)],
        }
        for d in user_documents()
    ]


def close_named(session, name: str, save: bool = False) -> dict:
    """Close one idle document for the memory guard; the active document stays active."""
    doc = app().listDocuments().get(name)
    if doc is None or users_of(doc):
        raise ToolError(
            "DOCUMENT_IN_USE", f"'{name}' is no longer open, or another document links to it now."
        )
    active = app().ActiveDocument
    if is_dirty(doc):
        if not save:
            raise ToolError("UNSAVED_CHANGES", f"'{doc.Label}' has unsaved changes.")
        session.activate(doc)
        save_document(session)
    close(session, doc)
    _close_unused(session)
    if active is not None and active is not doc and active.Name in app().listDocuments():
        session.activate(active)
    return {"closed": True}


def activate_document(session, title: str) -> dict:
    doc = find_document(title)
    if doc is None:
        raise ToolError(
            "DOCUMENT_NOT_FOUND",
            f"No open document is called '{title}'.",
            hint=f"Open: {', '.join(d.Label for d in user_documents()) or 'none'}.",
        )
    session.activate(doc)
    return {"document": doc.Label, "type": session.doc_type(doc)}


def list_documents(session) -> dict:
    active = app().ActiveDocument
    listed = [
        {
            "title": d.Label,
            "type": session.doc_type(d),
            "path": path_of(d) or None,
            "active": d is active,
            "unsaved_changes": is_dirty(d),
        }
        for d in user_documents()
    ]
    return {"count": len(listed), "active": active.Label if active else None, "documents": listed}


def rebuild_document(session, force: bool = False) -> dict:
    doc = session.active_doc()
    if force:
        for obj in doc.Objects:
            obj.touch()
    from .parameters import refresh_copies

    copies = refresh_copies(session, doc)
    count = rebuild(doc, force=True)
    out = {"rebuilt": count}
    if copies:
        out["configured_copies_updated"] = copies
    if session.doc_type(doc) == DRAWING:
        from .tables import refresh

        out["tables_updated"] = refresh(session, doc)
        doc.recompute()
    problems = errors_in(doc)
    out["feature_errors"] = len(problems)
    if problems:
        out["errors"] = problems
    return out


def history(session, action: str = "list", steps: int = 1) -> dict:
    """FreeCAD's undo list. Every tool call and plan step that changed the model is one entry."""
    doc = session.active_doc()
    action = one_of(action, "action", ("list", "undo", "redo"))
    out: dict = {"action": action}
    if action != "list":
        available = list(doc.UndoNames if action == "undo" else doc.RedoNames)
        if isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= len(available):
            raise ToolError(
                "INVALID_PARAMETER", f"steps must be 1 to {len(available)}." if available else f"There is nothing to {action}.",
                hint="history() lists the steps.",
            )  # fmt: skip
        for _ in range(steps):
            doc.undo() if action == "undo" else doc.redo()
        rebuild(doc)
        out["steps"] = available[:steps]
        touch(doc)
        problems = errors_in(doc)
        if problems:
            out["errors"] = problems
    out["undo"] = list(doc.UndoNames)[:_HISTORY]
    out["redo"] = list(doc.RedoNames)[:_HISTORY]
    return out


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------


def export_document(session, formats, output_path: str) -> dict:
    doc = session.active_doc()
    requested = [formats] if isinstance(formats, str) else list(formats)
    if not requested:
        raise ToolError("MISSING_PARAMETER", "Name at least one format.")
    names = []
    for item in requested:
        name = _ALIASES.get(str(item).strip().upper().lstrip("."), str(item).strip().upper().lstrip("."))
        if name not in EXPORT_FORMATS:
            hint = f"One of: {', '.join(EXPORT_FORMATS)}."
            if name in ("PARASOLID", "X_T", "EDRW", "SLDPRT"):
                hint = "FreeCAD has no writer for that proprietary format; use STEP. " + hint
            raise ToolError("UNSUPPORTED_FORMAT", f"Format {item!r} is not supported.", hint=hint)
        names.append(name)
    base = user_path(output_path)
    base.parent.mkdir(parents=True, exist_ok=True)
    doc.recompute()
    files, failures = [], []
    targets = {name: _export_target(base, name, len(names) == 1) for name in names}
    sheets_written = {t for n, t in targets.items() if EXPORT_FORMATS[n][1] == "page"}
    for name, target in targets.items():
        how = EXPORT_FORMATS[name][1]
        try:
            if how != "page":
                _WRITERS[how](session, doc, target, name)
            elif sheets_written:  # one go for PDF and SVG: a headless FreeCAD starts a helper for it
                pending, sheets_written = sorted(sheets_written), set()
                _write_pages(session, doc, pending)
            if not target.is_file() or target.stat().st_size == 0:
                raise ToolError("EXPORT_FAILED", f"FreeCAD wrote no {name} file.")
            files.append({"format": name, "path": str(target), "bytes": target.stat().st_size})
        except ToolError as exc:
            failures.append({"format": name, "code": exc.code, "error": exc.message, "hint": exc.hint})
        except Exception as exc:  # noqa: BLE001 - one format must not stop the others
            failures.append(
                {"format": name, "code": "EXPORT_FAILED", "error": f"{type(exc).__name__}: {exc}"}
            )
    if not files:
        first = failures[0]
        raise ToolError(
            first["code"],
            f"{first['format']}: {first['error']}",
            first.get("hint", ""),
            {"failures": failures},
        )
    out = {"exported": len(files), "requested": len(names), "files": files}
    if failures:
        out["failures"] = failures
    return out


def _export_target(base: Path, name: str, single: bool) -> Path:
    extension = EXPORT_FORMATS[name][0]
    if single and base.suffix:
        return base
    return base.with_suffix(extension) if _known(base) else base.with_name(base.name + extension)


def _known(path: Path) -> bool:
    return any(path.suffix.lower() == ext.lower() for ext, _ in EXPORT_FORMATS.values())


def exportable(session, doc) -> list:
    """What an export contains: the assembly, or every result object."""
    if session.doc_type(doc) == ASSEMBLY:
        return [o for o in doc.Objects if is_type(o, "Assembly::AssemblyObject") and not o.InList]
    found = selection.results(doc)
    if not found:
        meshes = [o for o in doc.Objects if is_type(o, "Mesh::Feature")]
        if meshes:
            return meshes
        raise ToolError("NOTHING_TO_EXPORT", f"'{doc.Label}' has no body to export.")
    return found


def _write_solid(session, doc, target: Path, name: str) -> None:
    objects = exportable(session, doc)
    if name == "BREP":
        import Part

        Part.makeCompound([Part.getShape(o) for o in objects]).exportBrep(str(target))
        return
    import Import

    Import.export(objects, str(target))


def _write_scene(session, doc, target: Path, name: str) -> None:
    import Import

    Import.export(exportable(session, doc), str(target))


def mesh_of(objects: list, deviation: float = _MESH_DEVIATION):
    import Mesh
    import MeshPart
    import Part

    whole = Mesh.Mesh()
    for obj in objects:
        if is_type(obj, "Mesh::Feature"):
            whole.addMesh(obj.Mesh)
            continue
        shape = Part.getShape(obj)
        whole.addMesh(
            MeshPart.meshFromShape(Shape=shape, LinearDeflection=deviation, AngularDeflection=0.2618)
        )
    return whole


def _write_mesh(session, doc, target: Path, name: str) -> None:
    mesh = mesh_of(exportable(session, doc))
    if not mesh.CountFacets:
        raise ToolError("EXPORT_FAILED", "The model produced an empty mesh.")
    mesh.write(str(target))


def _write_pages(session, doc, targets: list[Path]) -> None:
    from .sheets import active_page, export_pages
    from .tables import refresh

    refresh(session, doc)
    export_pages(session.require_doc(DRAWING), active_page(doc), targets)


def _write_flat(session, doc, target: Path, name: str) -> None:
    from .sheets import export_dxf

    if name == "DWG":
        converted = target.with_suffix(".dxf")
        export_dxf(session, doc, converted)
        import importDWG

        if importDWG.convertToDwg(str(converted), str(target)) is None or not target.is_file():
            raise ToolError(
                "REQUIRES_USER_ACTION",
                "DWG needs an external converter (LibreDWG, ODA File Converter or QCAD), which FreeCAD did not find.",
                hint="Export DXF instead, or install a converter and set it under Edit > Preferences > Import-Export > DWG.",
            )
        return
    export_dxf(session, doc, target)


def _write_assembly(session, doc, target: Path, name: str) -> None:
    doc = session.require_doc(ASSEMBLY)
    exportable(session, doc)[0].exportAsASMT(str(target))


def _write_ifc(session, doc, target: Path, name: str) -> None:
    from importers import exportIFC

    exportIFC.export(exportable(session, doc), str(target))


def _write_native(session, doc, target: Path, name: str) -> None:
    doc.saveCopy(str(target))


def _write_image(session, doc, target: Path, name: str) -> None:
    from .rendering import save_view

    save_view(session, doc, target, 1600, 1200)


_WRITERS = {
    "solid": _write_solid,
    "scene": _write_scene,
    "mesh": _write_mesh,
    "flat": _write_flat,
    "assembly": _write_assembly,
    "ifc": _write_ifc,
    "native": _write_native,
    "image": _write_image,
}


# ---------------------------------------------------------------------------
# configurations and custom properties
# ---------------------------------------------------------------------------


def set_configuration(session, name: str) -> dict:
    from . import parameters

    return parameters.activate_configuration(session, name)


def list_configurations(session) -> dict:
    from . import parameters

    return parameters.configurations(session)


#: Custom properties FreeCAD stores as document fields; the rest go to a property holder.
_DOCUMENT_FIELDS = {
    "company": "Company",
    "createdby": "CreatedBy",
    "author": "CreatedBy",
    "comment": "Comment",
}


def set_custom_properties(session, properties: dict, configuration: str = "") -> dict:
    doc = session.active_doc()
    meta = dict(doc.Meta)
    for key, value in properties.items():
        field = _DOCUMENT_FIELDS.get(str(key).lower())
        if field:
            setattr(doc, field, str(value))
        meta[str(key)] = str(value)
    doc.Meta = meta
    _refresh_title(session, doc)
    return {"properties": custom_properties(doc), "set": sorted(str(k) for k in properties)}


def custom_properties(doc) -> dict:
    return {k: v for k, v in (doc.Meta or {}).items() if not k.startswith("freecad_mcp.")}
