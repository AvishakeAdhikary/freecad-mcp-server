"""The tool wrapper, batches, units and settings, without FreeCAD."""

from __future__ import annotations

import asyncio
import base64
import json

import pytest

from freecad_mcp.config import load_config
from freecad_mcp.runtime import SESSION, mcp
from freecad_mcp.tools import plans
from freecad_mcp.tools.documents import list_documents
from freecad_mcp.util.result import ToolError
from freecad_mcp.util.units import UnitConverter, UnknownUnitError

PNG = base64.b64encode(b"\x89PNG picture").decode()


@pytest.fixture
def freecad(monkeypatch):
    """Answers for ``SESSION.call`` by operation; an exception is raised."""
    answers: dict = {}
    calls: list = []

    def call(target, args=(), kwargs=None, timeout=None):
        calls.append((target, args, kwargs))
        answer = answers.get(target, {})
        if isinstance(answer, Exception):
            raise answer
        return dict(answer) if isinstance(answer, dict) else answer

    monkeypatch.setattr(SESSION, "ensure", lambda *a, **k: {"launched": False})
    monkeypatch.setattr(SESSION, "call", call)
    monkeypatch.setattr("freecad_mcp.runtime.memory_check", lambda _op: None)
    answers["calls"] = calls
    return answers


def ask(name, arguments):
    return asyncio.run(mcp.call_tool(name, arguments))


class TestWrapper:
    def test_errors_become_an_envelope_with_code_and_hint(self, freecad):
        freecad["documents.list_documents"] = ToolError("NO_DOCUMENT", "Nothing is open.", hint="Open one.")
        answer = json.loads(list_documents())
        assert answer["ok"] is False
        assert answer["error"] == {"code": "NO_DOCUMENT", "message": "Nothing is open.", "hint": "Open one."}

    def test_an_unknown_argument_is_refused_with_the_likely_one(self, freecad):
        with pytest.raises(Exception, match="Did you mean 'analysis_type'"):
            ask("analyze_model", {"analysis_typ": "faces"})
        assert freecad["calls"] == []

    def test_lists_sent_as_json_text_are_accepted(self, freecad):
        answer = json.loads(plans.run_batch('[{"tool": "get_skill"}]'))
        assert answer["ok"]


class TestBatch:
    def test_later_calls_use_earlier_results(self, freecad):
        freecad["documents.list_documents"] = {"documents": [{"title": "Plate"}], "count": 1}
        freecad["documents.activate_document"] = {"document": "Plate"}
        answer = json.loads(
            plans.run_batch(
                [
                    {"tool": "list_documents", "id": "docs"},
                    {"tool": "activate_document", "args": {"title": {"$ref": "docs.data.documents.0.title"}}},
                ]
            )
        )
        assert answer["ok"], answer
        assert freecad["calls"][-1][1] == ("Plate",)

    def test_a_failure_stops_the_batch_and_is_named(self, freecad):
        freecad["documents.list_documents"] = ToolError("NO_DOCUMENT", "Nothing is open.")
        answer = json.loads(plans.run_batch([{"tool": "list_documents"}, {"tool": "get_skill"}]))
        assert not answer["ok"]
        assert len(answer["results"]) == 1
        everything = json.loads(
            plans.run_batch([{"tool": "list_documents"}, {"tool": "get_skill"}], stop_on_error=False)
        )
        assert [r["ok"] for r in everything["results"]] == [False, True]

    @pytest.mark.parametrize(
        ("call", "code"),
        [
            ({"tool": "run_batch", "args": {"calls": []}}, "UNKNOWN_TOOL"),
            ({"tool": "no_such_tool"}, "UNKNOWN_TOOL"),
            ({"tool": "activate_document", "args": {"title": {"$ref": "nope.data"}}}, "BATCH_REF_INVALID"),
        ],
    )
    def test_bad_calls_are_explained(self, freecad, call, code):
        answer = json.loads(plans.run_batch([call]))
        assert answer["results"][0]["error"]["code"] == code

    def test_pictures_come_as_images_after_the_text(self, freecad):
        freecad["rendering.get_view"] = {"png": PNG, "width": 10, "height": 10}
        text, picture = plans.run_batch([{"tool": "get_view", "id": "iso"}])
        assert json.loads(text)["results"][0]["pictures"] == [1]
        assert PNG not in text
        assert picture.data == b"\x89PNG picture"


class TestUnits:
    def test_lengths_become_millimetres(self):
        assert UnitConverter("mm").to_mm(2, "in") == pytest.approx(50.8)
        assert UnitConverter("in").to_mm(1) == pytest.approx(25.4)

    def test_a_misspelled_unit_is_an_error_not_a_guess(self):
        with pytest.raises(UnknownUnitError):
            UnitConverter("mm").to_mm(1, "milimeterz")


class TestConfig:
    def test_environment_overrides_and_bad_values_are_ignored(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FREECAD_MCP_CONFIG", str(tmp_path / "none.json"))
        monkeypatch.setenv("FREECAD_MCP_MODE", "headless")
        monkeypatch.setenv("FREECAD_MCP_ALLOW_EXEC", "off")
        monkeypatch.setenv("FREECAD_MCP_CALL_TIMEOUT", "soon")
        config = load_config()
        assert config.mode == "headless"
        assert config.allow_execute_python is False
        assert config.call_timeout == type(config)().call_timeout
