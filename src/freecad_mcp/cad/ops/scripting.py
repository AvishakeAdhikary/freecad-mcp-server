"""Python and macros inside FreeCAD: the way to anything the tools do not cover.

This runs arbitrary code with the user's privileges. It suits a local, single-user
workstation; set ``allow_execute_python: false`` anywhere else.
"""

from __future__ import annotations

import io
import json
import math
import os
import traceback
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from ...util.result import ToolError
from .. import selection
from ..session import app, errors_in, find_object, gui, user_path

_MOST = 500
MACRO_SUFFIXES = (".fcmacro", ".py")


def _allowed(session, what: str) -> None:
    if not session.config.allow_execute_python:
        raise ToolError(
            "EXECUTION_DISABLED",
            f"{what} is disabled by configuration.",
            hint="Set allow_execute_python to true in the server config to enable it. It grants arbitrary "
            "code execution, so leave it off for shared deployments.",
        )


def _namespace(session, converter, name: str) -> dict:
    import Part

    fc = app()
    doc = fc.ActiveDocument
    return {
        "Part": Part,
        "Vector": fc.Vector,
        "FreeCAD": fc,
        "App": fc,
        "Gui": gui(),
        "FreeCADGui": gui(),
        "doc": doc,
        "session": session,
        "sel": selection,
        "find": lambda label: find_object(fc.ActiveDocument, label),
        "uc": converter,
        "math": math,
        "json": json,
        "os": os,
        "result": None,
        "__name__": name,
    }


def _run(source: str, filename: str, namespace: dict, after=None) -> tuple[str, str]:
    """Run ``source``; everything it prints is captured. Errors keep their traceback."""
    out, err = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            exec(compile(source, filename, "exec"), namespace)  # noqa: S102 - the purpose of this tool
            if after is not None:
                after()
    except SyntaxError as exc:
        raise ToolError(
            "SYNTAX_ERROR",
            f"{exc.msg} (line {exc.lineno})",
            details={"line": exc.lineno, "offset": exc.offset, "text": exc.text},
        ) from None
    except SystemExit:
        pass  # a script may end itself; that must not end FreeCAD
    except Exception as exc:
        raise ToolError(
            "EXECUTION_ERROR",
            f"{type(exc).__name__}: {exc}",
            hint="The script raised and its changes to the active document were rolled back. See the traceback in details.",
            details={
                "traceback": _trace(exc, filename),
                "stdout": out.getvalue()[-4000:],
                "stderr": err.getvalue()[-4000:],
            },
        ) from None
    return out.getvalue(), err.getvalue()


def _trace(exc: BaseException, filename: str) -> str:
    """The traceback from the script's own first line on."""
    frames = traceback.extract_tb(exc.__traceback__)
    start = next((i for i, f in enumerate(frames) if f.filename == filename), 0)
    return "".join([*traceback.format_list(frames[start:][-12:]), *traceback.format_exception_only(exc)])


def _outcome(before: tuple | None) -> dict:
    """What the script did to the active document."""
    doc = app().ActiveDocument
    if doc is None:
        return {"document": None}
    doc.recompute()
    out: dict = {"document": doc.Label}
    if before is not None and before[0] == doc.Name:
        added = [o.Label for o in doc.Objects if o.Name not in before[1]]
        removed = len(before[1] - {o.Name for o in doc.Objects})
        if added:
            out["added"] = added[:50]
        if removed:
            out["removed"] = removed
    problems = errors_in(doc)
    if problems:
        out["feature_errors"] = problems[:10]
    return out


def _snapshot() -> tuple | None:
    doc = app().ActiveDocument
    return (doc.Name, {o.Name for o in doc.Objects}) if doc is not None else None


def execute_python(session, code: str, converter=None) -> dict:
    """Run Python in FreeCAD, on its main thread, as one undo step."""
    _allowed(session, "execute_python")
    if not code or not code.strip():
        raise ToolError("MISSING_PARAMETER", "code is required.")
    namespace = _namespace(session, converter, "__freecad_mcp_script__")
    before = _snapshot()
    out, err = _run(code, "<execute_python>", namespace)
    return {
        "stdout": out or None,
        "stderr": err or None,
        "result": describe(namespace.get("result")),
        **_outcome(before),
    }


def describe(value, depth: int = 6):
    """A script's result as something JSON can carry."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if depth and isinstance(value, (list, tuple, set, frozenset)):
        return [describe(item, depth - 1) for item in list(value)[:_MOST]]
    if depth and isinstance(value, dict):
        return {str(k): describe(v, depth - 1) for k, v in list(value.items())[:_MOST]}
    if hasattr(value, "UserString"):
        return value.UserString
    if all(hasattr(value, axis) for axis in "xyz"):
        return [value.x, value.y, value.z]
    if hasattr(value, "Label") and hasattr(value, "TypeId"):
        return f"{value.Label} ({value.TypeId})"
    return repr(value)[:4000]


def _macro(file_path: str) -> Path:
    given = user_path(file_path)
    folders = [Path(app().getUserMacroDir(True)), Path(app().getHomePath()) / "Macro"]
    for path in [given, *(folder / given for folder in folders)]:
        for candidate in (path, path.with_name(path.name + ".FCMacro")):
            if candidate.is_file() and candidate.suffix.lower() in MACRO_SUFFIXES:
                return candidate
    raise ToolError(
        "FILE_NOT_FOUND",
        f"No macro at '{file_path}'.",
        hint=f"Give the path of a .FCMacro or .py file, or the name of one in {folders[0]}.",
    )


def run_macro(session, file_path: str, procedure=None, arguments=None, converter=None) -> dict:
    """Run a FreeCAD macro, and optionally one function of it."""
    _allowed(session, "run_macro")
    path = _macro(file_path)
    values = dict(arguments or {})
    source = path.read_text(encoding="utf-8-sig")
    namespace = {**_namespace(session, converter, "__main__"), "__file__": str(path), "ARGS": values}

    def call() -> None:
        if not procedure:
            return
        function = namespace.get(procedure)
        if not callable(function):
            raise ToolError("MACRO_FAILED", f"'{path.name}' defines no function '{procedure}'.")
        namespace["result"] = function(**values)

    before = _snapshot()
    out, err = _run(source, str(path), namespace, call)
    return {
        "macro": str(path),
        "procedure": procedure,
        "stdout": out or None,
        "stderr": err or None,
        "result": describe(namespace.get("result")),
        **_outcome(before),
    }
