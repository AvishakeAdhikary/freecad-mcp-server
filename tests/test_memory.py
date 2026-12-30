"""The memory guard, offline: an injected probe and fake open documents.

What must hold: under low memory, idle saved documents close least recently used
first, until memory is back above target. The guard never closes the active,
pinned, leased or referenced documents, and never discards unsaved work without
consent. At critical memory, heavy operations are refused.
"""

from __future__ import annotations

import json
import os

import pytest

from freecad_mcp.config import Config
from freecad_mcp.memory import MemoryGuard, Snapshot, doc_key
from freecad_mcp.util.result import ToolError

TOTAL = 16000.0


class World:
    """Open documents behind the bridge, plus a probe whose free memory grows as they close."""

    def __init__(self, base_free: float, per_doc: float = 1500.0):
        self.app = {"pid": None}
        self.base_free = base_free
        self.per_doc = per_doc
        self.documents: list[dict] = []
        self.closed: list[str] = []
        self.saved: list[str] = []

    def add(self, title, path=None, *, dirty=False, active=False, used_by=()):
        self.documents.append(
            {"name": title.replace(".", "_"), "title": title, "path": path, "type": "PART",
             "dirty": dirty, "active": active, "used_by": list(used_by)}
        )  # fmt: skip

    def call(self, target, args=(), kwargs=None, timeout=None):
        if target == "documents.inventory":
            return [dict(d) for d in self.documents]
        assert target == "documents.close_named"
        doc = next(d for d in self.documents if d["name"] == args[0])
        if kwargs["save"]:
            self.saved.append(doc["title"])
        else:
            assert not doc["dirty"], "unsaved work would be lost"
        self.closed.append(doc["title"])
        self.documents.remove(doc)
        return {}

    def probe(self) -> Snapshot:
        free = self.base_free + self.per_doc * len(self.closed)
        return Snapshot(total_mb=TOTAL, available_mb=free, commit_available_mb=free)


def guard_for(world: World, tmp_path, **settings) -> tuple[MemoryGuard, object]:
    config = Config(
        log_file="",
        memory_min_free_mb=settings.pop("min_free", 2048),
        memory_min_free_percent=settings.pop("min_percent", 0.0),
        memory_critical_free_mb=settings.pop("critical", 1024),
        **settings,
    )
    guard = MemoryGuard(config, root=tmp_path / "state", probe=world.probe, clock=lambda: 1000.0)
    return guard, world


def test_nothing_happens_when_memory_is_fine(tmp_path):
    world = World(base_free=8000)
    world.add("A.FCStd", "C:/w/A.FCStd")
    guard, session = guard_for(world, tmp_path)
    assert not guard.needs_attention()
    assert guard.check(session, "open_document") is None
    assert world.closed == []


def test_low_memory_closes_clean_idle_documents_lru_first_until_target(tmp_path):
    world = World(base_free=1500)  # target is 2048 * 1.25 = 2560: one close is enough
    world.add("Old.FCStd", "C:/w/Old.FCStd")
    world.add("Newer.FCStd", "C:/w/Newer.FCStd")
    world.add("Active.FCStd", "C:/w/Active.FCStd", active=True)
    guard, session = guard_for(world, tmp_path)
    guard.ledger.touch("Old.FCStd", "C:/w/Old.FCStd", 10.0)
    guard.ledger.touch("Newer.FCStd", "C:/w/Newer.FCStd", 20.0)

    assert guard.needs_attention()
    report = guard.check(session, "open_document")
    assert world.closed == ["Old.FCStd"]
    assert report["closed"] == ["Old.FCStd"]
    assert report["memory"]["free_mb"] == 3000


def test_active_pinned_and_referenced_documents_are_never_closed(tmp_path):
    world = World(base_free=500, per_doc=0)  # memory never recovers: try everything
    world.add("Active.FCStd", "C:/w/Active.FCStd", active=True)
    world.add("Pinned.FCStd", "C:/w/Pinned.FCStd")
    world.add("Child.FCStd", "C:/w/Child.FCStd", used_by=["Top"])
    world.add("Free.FCStd", "C:/w/Free.FCStd")
    guard, session = guard_for(world, tmp_path)
    guard.pin(["Pinned.FCStd"], session)

    guard.check(session, "list_documents")
    assert "Active.FCStd" not in world.closed
    assert "Pinned.FCStd" not in world.closed
    assert "Child.FCStd" not in world.closed
    assert "Free.FCStd" in world.closed


def test_documents_another_agent_uses_are_protected_by_its_lease(tmp_path):
    world = World(base_free=500, per_doc=0)
    world.add("Theirs.FCStd", "C:/w/Theirs.FCStd")
    world.add("Mine.FCStd", "C:/w/Mine.FCStd")
    guard, session = guard_for(world, tmp_path)
    other = os.getppid()  # a live process that is not this one
    leases = tmp_path / "state" / "leases"
    leases.mkdir(parents=True)
    payload = {
        "pid": other,
        "written": 1000.0,
        "used": {doc_key("Theirs.FCStd", "C:/w/Theirs.FCStd"): 990.0},
    }
    (leases / f"{other}.json").write_text(json.dumps(payload), encoding="utf-8")

    guard.check(session, "list_documents")
    assert world.closed == ["Mine.FCStd"]
    status = {d["title"]: d for d in guard.status(session)["documents"]}
    assert "another agent" in status["Theirs.FCStd"]["kept"]


def test_unsaved_documents_need_confirmation_under_the_default_policy(tmp_path):
    world = World(base_free=500, per_doc=0)
    world.add("Dirty.FCStd", "C:/w/Dirty.FCStd", dirty=True)
    guard, session = guard_for(world, tmp_path)

    report = guard.check(session, "list_documents")
    assert world.closed == []
    assert world.saved == []
    assert report["needs_confirmation"] == [{"title": "Dirty.FCStd", "path": "C:/w/Dirty.FCStd"}]
    assert "manage_memory" in report["hint"]

    # The user agreed: save, then close.
    report = guard.release(session, save=["Dirty.FCStd"])
    assert world.saved == ["Dirty.FCStd"]
    assert world.closed == ["Dirty.FCStd"]
    assert report["saved"] == ["Dirty.FCStd"]


def test_auto_policy_saves_documents_with_a_path_but_never_untitled_ones(tmp_path):
    world = World(base_free=500, per_doc=0)
    world.add("Part3", None, dirty=True)  # never saved: no path
    world.add("Dirty.FCStd", "C:/w/Dirty.FCStd", dirty=True)
    guard, session = guard_for(world, tmp_path, memory_save_policy="auto")

    report = guard.check(session, "list_documents")
    assert world.saved == ["Dirty.FCStd"]
    assert world.closed == ["Dirty.FCStd"]
    assert "Part3" not in world.closed
    assert report["needs_confirmation"] == [{"title": "Part3", "path": None}]


def test_never_policy_only_reports(tmp_path):
    world = World(base_free=500, per_doc=0)
    world.add("Dirty.FCStd", "C:/w/Dirty.FCStd", dirty=True)
    guard, session = guard_for(world, tmp_path, memory_save_policy="never")
    report = guard.check(session, "list_documents")
    assert world.closed == []
    assert world.saved == []
    assert report is None  # nothing was done, so nothing is said


def test_critical_memory_refuses_heavy_operations_only(tmp_path):
    world = World(base_free=600, per_doc=0)
    world.add("Active.FCStd", "C:/w/Active.FCStd", active=True)
    guard, session = guard_for(world, tmp_path)

    with pytest.raises(ToolError) as error:
        guard.check(session, "execute_cad_plan")
    assert error.value.code == "MEMORY_LOW"
    guard.check(session, "analyze_model")  # a read still runs


def test_open_document_limit_closes_extra_idle_documents(tmp_path):
    world = World(base_free=9000)
    for name in ("A", "B", "C"):
        world.add(f"{name}.FCStd", f"C:/w/{name}.FCStd")
    guard, session = guard_for(world, tmp_path, memory_max_open_documents=2)
    for when, name in enumerate(("A", "B", "C")):
        guard.ledger.touch(f"{name}.FCStd", f"C:/w/{name}.FCStd", float(when))

    assert guard.needs_attention()
    guard.check(session, "list_documents")
    assert world.closed == ["A.FCStd"]


def test_dry_run_reports_without_closing(tmp_path):
    world = World(base_free=500, per_doc=0)
    world.add("A.FCStd", "C:/w/A.FCStd")
    guard, session = guard_for(world, tmp_path)
    report = guard.release(session, documents=["A.FCStd"], dry_run=True)
    assert report["closed"] == ["A.FCStd"]
    assert report["dry_run"]
    assert world.closed == []


def test_disabled_guard_does_nothing(tmp_path):
    world = World(base_free=100, per_doc=0)
    world.add("A.FCStd", "C:/w/A.FCStd")
    guard, session = guard_for(world, tmp_path, memory_guard=False)
    assert not guard.needs_attention()
    assert guard.check(session, "execute_cad_plan") is None
