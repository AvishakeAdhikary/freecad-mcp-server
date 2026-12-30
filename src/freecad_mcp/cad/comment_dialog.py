"""The person's side of review comments: right-click a face, type what should change."""

from __future__ import annotations

from ..util.result import ToolError
from .session import app, gui


def add() -> None:
    from PySide import QtWidgets

    from .host import SESSION
    from .ops import comments
    from .steps import transaction

    window, doc = gui(), app().ActiveDocument
    if doc is None:
        return
    target = None
    for one in window.Selection.getSelectionEx(doc.Name, 0)[:1]:
        path = (one.SubElementNames or [""])[0]
        point = one.PickedPoints[0] if one.PickedPoints else None
        target = comments.picked(doc, one.Object, path, point)
    subject = (
        f"About {target.obj.Label} {target.sub.split('.')[-1]}".strip() if target else "About the whole model"
    )
    text, accepted = QtWidgets.QInputDialog.getMultiLineText(
        window.getMainWindow(), "Comment for the agent", f"{subject}. What should change?"
    )
    if not accepted or not text.strip():
        return
    try:
        transaction(
            SESSION,
            "Comment",
            lambda: comments.create(SESSION, doc, text, "user", target, target.point if target else None),
        )
    except ToolError as exc:
        app().Console.PrintError(f"{exc}\n")
