"""Running plans: what is sent, what a failure leaves behind, timeouts and resume.

The real runner and compiler against a recording stand-in for FreeCAD. What FreeCAD does with
each request is covered by the live tests in ``tests/integration``.
"""

from __future__ import annotations

import json

import pytest
from fakes import FakeFreeCAD

from freecad_mcp import dsl
from freecad_mcp.cad import table
from freecad_mcp.dsl.steps import TARGETS as ALLOWED
from freecad_mcp.execution import TARGETS, CheckpointStore, ExecutionRecord, Runner
from freecad_mcp.tools import plans
from freecad_mcp.util.result import ToolError

PLAN = """
version: 1
document: {mode: active}
units: mm
features:
  - {id: base_sketch, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}
  - {id: base, op: extrude, profile: base_sketch, depth: 5}
  - id: hole_sketch
    op: sketch
    on: {of: base, select: front}
    entities: [{type: circle, cx: 40, cy: 30, radius: 4}]
  - {id: hole, op: cut, profile: hole_sketch, through_all: true}
verification:
  expect: {bodies: 1}
"""
ORDER = ["base_sketch", "base", "hole_sketch", "hole"]
FAILED = ToolError("FEATURE_FAILED", "The cut removed nothing.", hint="Check the sketch.")
RUNNING = ToolError("TASK_RUNNING", "FreeCAD is still working on this.")


@pytest.fixture
def store(tmp_path):
    return CheckpointStore(tmp_path / "executions")


def run(cad, store, plan=PLAN, **kwargs):
    ir, steps = dsl.prepare(plan)
    return Runner(cad, store).run(ir, steps, **kwargs)


def test_every_plan_target_is_an_operation_the_bridge_accepts():
    assert set(TARGETS) == set(ALLOWED)
    assert set(TARGETS) <= table.names()


class TestSuccess:
    def test_one_request_per_step_and_nothing_extra(self, store):
        cad = FakeFreeCAD()
        result = run(cad, store)
        assert cad.methods() == ["open_plan", *["step"] * 4, "finish_plan", "verify"]
        assert result["ok"]
        assert result["status"] == "done"
        assert result["completed"] == ORDER

    def test_selectors_travel_unresolved(self, store):
        cad = FakeFreeCAD()
        run(cad, store)
        step = next(p for m, p in cad.sent if m == "step" and p["id"] == "hole_sketch")
        assert step["calls"][0]["kwargs"]["face_index"] == {"$selector": "on", "many": False}
        assert step["selectors"]["on"]["of"] == "base"
        assert json.dumps(cad.sent)  # everything fits through the bridge

    def test_the_answer_is_compact(self, store):
        result = run(FakeFreeCAD(), store)
        assert len(json.dumps(result, separators=(",", ":"))) < 300
        assert "features" not in result  # tree names equal the plan's ids

    def test_verification_failure(self, store):
        cad = FakeFreeCAD()
        cad.verify_ok = False
        result = run(cad, store)
        assert not result["ok"]
        assert result["status"] == "verify_failed"
        assert result["error"]["code"] == "VERIFICATION_FAILED"


class TestFailure:
    def test_completed_work_stays_and_the_step_is_named(self, store):
        cad = FakeFreeCAD({"hole_sketch": FAILED})
        result = run(cad, store)
        assert result["status"] == "partial"
        assert result["completed"] == ["base_sketch", "base"]
        assert result["failed"] == "hole_sketch"
        assert result["error"]["code"] == "FEATURE_FAILED"
        assert result["error"]["hint"] == "Check the sketch."
        assert result["not_run"] == ["hole"]
        assert result["execution_id"] in result["resume"]

    def test_first_step_failure_is_status_failed(self, store):
        assert run(FakeFreeCAD({"base_sketch": FAILED}), store)["status"] == "failed"

    def test_the_scan_adds_other_problems_and_a_suggestion(self, store):
        cad = FakeFreeCAD({"base": FAILED})
        cad.scan_answer = {
            "suggestion": "depth 4 works",
            "also_failing": [{"id": "hole", "code": "SELECTOR_NO_MATCH"}],
        }
        result = run(cad, store)
        assert cad.methods().count("scan") == 1
        assert result["error"]["suggestion"] == "depth 4 works"
        assert result["also_failing"][0]["id"] == "hole"

    def test_a_failing_scan_never_hides_the_original_error(self, store):
        cad = FakeFreeCAD({"base": FAILED})
        cad.scan_answer = None
        assert run(cad, store)["error"]["code"] == "FEATURE_FAILED"

    def test_an_unexpected_exception_is_a_failed_step(self, store):
        cad = FakeFreeCAD({"base": RuntimeError("OCCError")})
        assert run(cad, store)["error"] == {"code": "STEP_FAILED", "message": "OCCError"}


class TestTimeoutAndResume:
    def test_a_running_step_is_unknown_and_not_scanned(self, store):
        cad = FakeFreeCAD({"hole": RUNNING})
        first = run(cad, store)
        assert first["error"]["code"] == "STEP_OUTCOME_UNKNOWN"
        assert "scan" not in cad.methods()
        assert store.load(first["execution_id"]).nodes["hole"].status == "unknown"

    def test_a_step_that_finished_late_is_adopted_not_repeated(self, store):
        cad = FakeFreeCAD({"hole": RUNNING})
        first = run(cad, store)
        cad.finished_late = {"hole"}
        cad.fail.clear()
        second = run(cad, store, resume_from=first["execution_id"])
        assert second["ok"]
        assert cad.steps().count("hole") == 1
        assert "kept" in second["reconciled"]["hole"]

    def test_a_step_that_never_finished_runs_again(self, store):
        cad = FakeFreeCAD({"hole": RUNNING})
        first = run(cad, store)
        cad.fail.clear()
        second = run(cad, store, resume_from=first["execution_id"])
        assert second["ok"]
        assert cad.steps().count("hole") == 2

    def failed_hole(self, store):
        cad = FakeFreeCAD({"hole": FAILED})
        first = run(cad, store)
        cad.fail.clear()
        cad.sent.clear()
        return cad, first["execution_id"]

    def test_resume_skips_completed_steps(self, store):
        cad, execution = self.failed_hole(store)
        assert run(cad, store, resume_from=execution)["ok"]
        assert cad.steps() == ["hole"]

    def test_resume_accepts_an_edit_to_the_failed_step(self, store):
        cad, execution = self.failed_hole(store)
        edited = PLAN.replace("through_all: true", "depth: 3")
        second = run(cad, store, edited, resume_from=execution)
        assert second["ok"]
        assert second["plan_id"] == dsl.prepare(edited)[0].plan_id
        assert cad.steps() == ["hole"]

    def test_resume_accepts_steps_added_at_the_end(self, store):
        cad, execution = self.failed_hole(store)
        longer = PLAN.replace("verification:", EXTRA + "verification:")
        assert run(cad, store, longer, resume_from=execution)["ok"]
        assert cad.steps() == ["hole", "extra"]

    def test_resume_refuses_an_edited_completed_step(self, store):
        cad, execution = self.failed_hole(store)
        with pytest.raises(ToolError, match="base") as exc:
            run(cad, store, PLAN.replace("depth: 5", "depth: 6"), resume_from=execution)
        assert exc.value.code == "RESUME_MISMATCH"

    def test_resume_refuses_a_new_step_before_completed_ones(self, store):
        cad, execution = self.failed_hole(store)
        earlier = PLAN.replace("  - {id: base, op: extrude", EXTRA + "  - {id: base, op: extrude")
        with pytest.raises(ToolError, match="extra") as exc:
            run(cad, store, earlier, resume_from=execution)
        assert exc.value.code == "RESUME_MISMATCH"

    def test_resume_refuses_when_completed_work_disappeared(self, store):
        cad, execution = self.failed_hole(store)
        del cad.built["base"]
        with pytest.raises(ToolError) as exc:
            run(cad, store, resume_from=execution)
        assert exc.value.details["missing"] == ["base"]

    def test_unknown_execution_id(self, store):
        with pytest.raises(ToolError) as exc:
            run(FakeFreeCAD(), store, resume_from="0123456789ab")
        assert exc.value.code == "RESUME_MISMATCH"


EXTRA = "  - {id: extra, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 1}]}\n"


class TestCheckpoints:
    def test_round_trip_through_disk(self, store, tmp_path):
        result = run(FakeFreeCAD(), store)
        record = CheckpointStore(tmp_path / "executions").load(result["execution_id"])
        assert isinstance(record, ExecutionRecord)
        assert record.status == "done"
        assert record.features() == {i: i for i in ORDER}

    @pytest.mark.parametrize("bad", ["../../etc/passwd", "short", "ZZZZZZZZZZZZ", None])
    def test_ids_never_reach_the_file_system_unchecked(self, store, bad):
        assert store.load(bad) is None

    def test_an_unwritable_folder_still_runs(self, tmp_path):
        blocker = tmp_path / "file"
        blocker.write_text("x")
        result = run(FakeFreeCAD(), CheckpointStore(blocker / "sub"))
        assert result["ok"]
        assert "checkpoint_warning" in result


class TestTools:
    @pytest.fixture(autouse=True)
    def _never_connect(self, monkeypatch):
        from freecad_mcp.runtime import SESSION

        monkeypatch.setattr(SESSION, "ensure", lambda *a, **k: pytest.fail("connected"))

    def test_inspect(self):
        assert json.loads(plans.inspect_cad_plan(PLAN))["data"]["valid"] is True
        bad = json.loads(plans.inspect_cad_plan("version: 1\nfeatures: [{id: x, op: nope}]"))
        assert bad["data"]["valid"] is False

    def test_dry_run_never_connects(self):
        answer = json.loads(plans.execute_cad_plan(PLAN, dry_run=True, verbose=True))
        assert answer["ok"]
        assert answer["status"] == "dry_run"
        assert answer["order"][0] == "base_sketch"
        assert answer["compiled"][1]["calls"][0]["call"] == "features.extrude_feature"

    def test_an_invalid_plan_is_reported_not_executed(self):
        answer = json.loads(plans.execute_cad_plan("version: 1\nfeatures: [{id: x, op: nope}]"))
        assert not answer["ok"]
        assert answer["error"]["code"] == "DSL_UNSUPPORTED_OP"
