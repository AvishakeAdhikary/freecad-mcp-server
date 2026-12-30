"""What every tool shares: configuration, the FreeCAD session, and the ``@tool`` decorator.

A tool body validates nothing about the connection and catches nothing. It returns
``(message, data)``, and the decorator connects to FreeCAD, runs the memory guard, wraps
the outcome (or any exception) in the standard envelope and turns ``data["png"]`` into an
MCP image. ``TOOLS`` keeps the unwrapped callables, so ``run_batch`` does not go through JSON.
"""

from __future__ import annotations

import base64
import difflib
import functools
import inspect
import logging
import logging.handlers
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Image, MCPServer
from mcp_types import ToolAnnotations
from pydantic import create_model, model_validator

from .bridge.client import FreeCADSession
from .config import load_config
from .execution import CheckpointStore, Runner
from .execution.project import ProjectRunner, ProjectStore
from .memory import MemoryGuard
from .skills import (
    SkillsCatalogExtension,
    register_skill_prompts,
    register_skill_resources,
    server_instructions,
)
from .util import result as R
from .util import units

logger = logging.getLogger("freecad_mcp")

CONFIG = load_config()
SESSION = FreeCADSession(CONFIG)
CONVERTER = units.UnitConverter(CONFIG.default_unit)
CHECKPOINTS = CheckpointStore(CONFIG.state_dir or None)
RUNNER = Runner(SESSION, CHECKPOINTS)
GUARD = MemoryGuard(CONFIG)
PROJECTS = ProjectRunner(SESSION, RUNNER, ProjectStore(CHECKPOINTS), GUARD)
#: Plans and projects run one at a time per server process, so concurrent
#: sub-agents sharing this server cannot interleave their steps.
RUN_LOCK = threading.RLock()

mcp = MCPServer("freecad", instructions=server_instructions(), extensions=[SkillsCatalogExtension()])
register_skill_resources(mcp)
register_skill_prompts(mcp)

#: Tool name -> ``call(arguments) -> (envelope, png pictures)``.
TOOLS: dict[str, Callable[[dict], tuple[dict, list[bytes]]]] = {}


def configure_logging() -> None:
    """Log to a file only: stdout is the MCP transport and must stay clean."""
    root = logging.getLogger("freecad_mcp")
    root.setLevel(CONFIG.numeric_log_level())
    if root.handlers:
        return
    if not CONFIG.log_file:
        root.addHandler(logging.NullHandler())
        return
    path = Path(CONFIG.log_file)
    if not path.is_absolute():
        path = SESSION.root / path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=4_000_000, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
        root.addHandler(handler)
    except OSError:
        root.addHandler(logging.NullHandler())


def tool(*, connect: bool = True, read_only: bool = False) -> Callable:
    """Register a function as an MCP tool named after it.

    ``connect=False`` is for tools that work without FreeCAD. ``read_only`` tells hosts the
    tool changes nothing, so they can run it without asking.
    """

    def decorator(func: Callable) -> Callable:
        name = func.__name__
        signature = inspect.signature(func)
        structured = _structured(func)

        def call(arguments: dict) -> tuple[dict, list[bytes]]:
            pictures: list[bytes] = []
            try:
                bound = _bind(signature, structured, arguments)
                memory = None
                if connect:
                    SESSION.ensure()
                    light = bound.arguments.get("action") in ("results", "delete")
                    memory = memory_check("" if light else name)
                outcome = func(*bound.args, **bound.kwargs)
                if isinstance(outcome, dict):  # the plan tools build their own envelope
                    return outcome, pictures
                if isinstance(outcome[0], dict):  # a batch, with the pictures of its calls
                    return outcome
                message, data = outcome
                if isinstance(data, dict) and "png" in data:
                    pictures.append(base64.b64decode(data.pop("png")))
                return R.ok(name, message, data, _state(memory) if connect else None), pictures
            except BaseException as exc:  # noqa: BLE001 - every failure is reported
                return R.from_exception(name, exc), pictures

        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            payload, pictures = call({**dict(zip(signature.parameters, args, strict=False)), **kwargs})
            text = R.dump(payload)
            return [text, *(Image(data=p, format="png") for p in pictures)] if pictures else text

        TOOLS[name] = call
        # Unstructured: a structured copy would send every result twice.
        hints = ToolAnnotations(read_only_hint=True) if read_only else None
        mcp.tool(annotations=hints, structured_output=False)(wrapper)
        registered = mcp._tool_manager.get_tool(name)
        registered.parameters = _brief(registered.parameters)
        registered.fn_metadata.arg_model = _strict(registered.fn_metadata.arg_model)
        return wrapper

    return decorator


def _strict(model):
    """The argument model, refusing names it does not know: by default they vanish unnoticed."""
    known = list(model.model_fields)

    def check(cls, values):
        for name in values if isinstance(values, dict) else ():
            if name not in known:
                near = difflib.get_close_matches(name, known, 1, 0.5)
                guess = f" Did you mean '{near[0]}'?" if near else ""
                raise ValueError(
                    f"There is no argument '{name}'.{guess} Arguments: {', '.join(known) or 'none'}."
                )
        return values

    validators = {"check_names": model_validator(mode="before")(classmethod(check))}
    return create_model(model.__name__, __base__=model, __validators__=validators)


def _brief(schema: dict) -> dict:
    """The same input schema in fewer words: an optional parameter is simply not required.

    Null is still accepted; only the description every session loads gets shorter.
    """
    properties = {}
    for name, entry in schema.get("properties", {}).items():
        entry = {k: v for k, v in entry.items() if k != "title" and not (k == "default" and v is None)}
        options = [o for o in entry.get("anyOf", ()) if o != {"type": "null"}]
        if len(options) == 1:
            del entry["anyOf"]
            entry = {**options[0], **entry}
        if entry.get("items") == {} or entry.get("additionalProperties") is True:
            entry = {k: v for k, v in entry.items() if k not in ("items", "additionalProperties")}
        properties[name] = entry
    return {**{k: v for k, v in schema.items() if k != "title"}, "properties": properties}


def _structured(func: Callable) -> dict[str, type]:
    """Parameters annotated as a list or an object, which some clients send as a JSON string."""
    kinds = {}
    for name, annotation in func.__annotations__.items():
        text = str(annotation)
        if "str |" in text:
            continue
        if text.startswith("list"):
            kinds[name] = list
        elif text.startswith("dict"):
            kinds[name] = dict
    return kinds


def _bind(
    signature: inspect.Signature, structured: dict[str, type], arguments: dict
) -> inspect.BoundArguments:
    try:
        bound = signature.bind(**arguments)
    except TypeError as exc:
        raise R.ToolError(
            "INVALID_PARAMETER", f"{exc}.", hint=f"Parameters: {', '.join(signature.parameters)}."
        ) from None
    for name, kind in structured.items():
        value = bound.arguments.get(name)
        if value in (None, ""):
            bound.arguments.pop(name, None)
        else:
            bound.arguments[name] = R.parse_json_arg(value, name, kind)
    bound.apply_defaults()
    return bound


def _state(memory: dict | None) -> dict | None:
    state = {k: v for k, v in (SESSION.state or {}).items() if v is not None}
    GUARD.touch(state.get("document"), state.get("path"))
    if memory:
        state["memory"] = memory
    return state


def memory_check(operation: str) -> dict | None:
    """The memory guard's pass before a call (see memory.py). Free unless memory is low.

    May close idle, saved documents; raises ``MEMORY_LOW`` for a heavy operation when
    memory is critical. Any other failure of the guard never blocks the tool itself.
    """
    try:
        return GUARD.check(SESSION, operation) if GUARD.needs_attention() else None
    except R.ToolError as exc:
        if exc.code == "MEMORY_LOW":
            raise
        logger.info("memory guard skipped: %s", exc)
    except Exception as exc:  # noqa: BLE001 - the guard is advisory
        logger.info("memory guard skipped: %s", exc)
    return None


def counted(data: dict) -> str:
    """``12 face, 30 edge`` from the ``*_count`` entries of a result."""
    return ", ".join(f"{v} {k[:-6].replace('_', ' ')}(s)" for k, v in data.items() if k.endswith("_count"))


def selector(kind: str, spec: dict, unit: str | None = None) -> dict[str, Any]:
    """A plan-language selector written in a tool argument, checked and ready to send."""
    from .dsl import nested

    return nested.selector(kind, spec, _converted(unit), "select").to_dict()


def entity(record: dict, unit: str | None = None) -> dict:
    """A component's face or edge: ``component`` and ``kind``, with ``index`` or selector fields."""
    from .dsl.registry import component_entity

    return component_entity(record, _converted(unit), "entity")


def faces_argument(value, unit: str | None = None, kind: str = "faces"):
    """Faces (or edges) for an analysis or a CAM job: numbers pass through, selectors get checked."""
    if isinstance(value, dict):
        return (
            entity({"kind": kind[:-1], **value}, unit)
            if "component" in value
            else selector(kind, value, unit)
        )
    if isinstance(value, (list, tuple)):
        return [faces_argument(v, unit, kind) if isinstance(v, dict) else v for v in value]
    return value


def _converted(unit: str | None) -> Callable:
    def convert(value, dimension: str, path: str) -> float:
        try:
            return CONVERTER.to_mm(float(value), unit) if dimension == "length" else float(value)
        except (TypeError, ValueError):
            raise R.ToolError("INVALID_PARAMETER", f"{path} must be a number, not {value!r}.") from None

    return convert
