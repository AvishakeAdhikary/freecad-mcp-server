"""The invisible FreeCAD that exports sheets: how it is started, and what a failure tells."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from freecad_mcp.cad import offscreen
from freecad_mcp.cad.ops import shapes
from freecad_mcp.util.result import ToolError


@pytest.fixture(autouse=True)
def _any_program(monkeypatch):
    monkeypatch.setattr(offscreen, "_check_plugin", lambda program: None)


def test_it_never_sees_a_display(monkeypatch, tmp_path):
    for name in ("DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.setenv(name, ":0")
    seen = {}
    monkeypatch.setattr(subprocess, "run", lambda command, **options: seen.update(options["env"]))
    offscreen._run("freecad", tmp_path)
    assert seen["QT_QPA_PLATFORM"] == "offscreen"
    assert not {"DISPLAY", "WAYLAND_DISPLAY"} & set(seen)


def test_a_timeout_says_where_it_was_stuck(monkeypatch, tmp_path):
    def hang(command, stdout, timeout, **options):
        stdout.write(b"a warning\n")
        (tmp_path / "stack.txt").write_text("line 27 in settle\n", encoding="utf-8")
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(subprocess, "run", hang)
    with pytest.raises(ToolError) as caught:
        offscreen._run("freecad", tmp_path)
    assert caught.value.code == "EXPORT_FAILED"
    assert caught.value.details == {"log": "a warning", "stuck_at": "line 27 in settle"}


@pytest.mark.parametrize(
    "names", [("make_shape_string", "make_shapestring"), ("make_shapestring",), ("make_shape_string",)]
)
def test_text_works_with_the_old_and_the_new_name(names):
    draft = SimpleNamespace(**{name: name for name in names})
    assert shapes._shape_string(draft) == names[0]
