"""Memory guard and workflow skills."""

from __future__ import annotations

from .. import skills
from ..runtime import GUARD, SESSION, tool
from ..util.result import ToolError, one_of


@tool()
def manage_memory(
    action: str = "status",
    documents: list[str] | None = None,
    save: list[str] | None = None,
    target_free_mb: float | None = None,
    dry_run: bool = False,
):
    """See and free system memory. Idle, saved documents are closed automatically when memory is
    low; unsaved ones are reported in ``state.memory.needs_confirmation``.

    Args:
        action: ``status``, ``release`` (close documents), ``pin`` or ``unpin`` (never close them).
        documents: Titles or paths. For release, omit for every idle document.
        save: Unsaved documents the **user agreed** to have saved and closed. Ask first.
        target_free_mb: Stop once this much is free.
        dry_run: Only say what release would close.
    """
    kind = one_of(action, "action", {"status", "release", "pin", "unpin"})
    if kind == "status":
        data = GUARD.status(SESSION)
        return f"{data['memory']['free_mb']} MB free; {len(data['documents'])} document(s) open.", data
    if kind in ("pin", "unpin"):
        if not documents:
            raise ToolError("MISSING_PARAMETER", f"{kind} needs documents.")
        done = GUARD.pin([str(n) for n in documents], SESSION, pinned=kind == "pin")
        return f"{kind.capitalize()}ned {len(done)} document(s).", {kind + "ned": done}
    data = GUARD.release(
        SESSION,
        documents=documents,
        save=save,
        target_free_mb=None if documents else target_free_mb,
        dry_run=dry_run,
    )
    data["memory"] = GUARD.snapshot(SESSION).describe()
    return f"Closed {len(data['closed'])} document(s).", data


@tool(connect=False, read_only=True)
def get_skill(name: str | None = None, file: str | None = None):
    """Instructions for doing a CAD task in the fewest calls. Load the matching one before a
    multi-step task.

    Args:
        name: Skill name. Omit for the list.
        file: One of its reference files.
    """
    if not name:
        items = skills.catalog()
        return f"{len(items)} skills.", {"skills": items}
    try:
        data = skills.read_skill(name, file)
    except KeyError as exc:
        raise ToolError("SKILL_NOT_FOUND", str(exc.args[0]), hint="get_skill() lists them.") from None
    return f"Skill {data['skill']}/{data['file']}.", data
