"""Every plan op, and every variant of one, has a live test. Checked here without FreeCAD."""

from __future__ import annotations

import sys
import typing
from pathlib import Path

import pytest
import yaml

from freecad_mcp import dsl
from freecad_mcp.cad.ops.mates import ENGINE_TYPES
from freecad_mcp.dsl.registry import ENTITY_FIELDS, REGISTRY

sys.path.insert(0, str(Path(__file__).parent / "integration"))
from op_cases import ELSEWHERE, MATE_CASES, PART_CASES, REFUSED, SHEET_CASES

LIVE = "".join(
    p.read_text(encoding="utf-8") for p in (Path(__file__).parent / "integration").glob("test_live_*.py")
)
PLANS = {name: text for name, (text, _) in PART_CASES.items()} | SHEET_CASES | REFUSED
STANDARD_MATES = {
    "coincident", "concentric", "parallel", "perpendicular", "tangent", "distance", "angle", "lock",
}  # fmt: skip


def variants(op: str) -> set[str]:
    """``op.variant`` for each word its ``type`` or ``action`` field takes."""
    out = set()
    for name in ("type", "action"):
        field = REGISTRY[op].model.model_fields.get(name)
        if field is not None:
            for part in (field.annotation, *typing.get_args(field.annotation)):
                out |= {f"{op}.{word}" for word in typing.get_args(part) if isinstance(word, str)}
    return out


def tried() -> set[str]:
    done = set()
    for text in PLANS.values():
        for step in yaml.safe_load(text):
            done |= {step["op"], f"{step['op']}.{step.get('type') or step.get('action')}"}
            done |= {f"sketch.{e['type']}" for e in step.get("entities", ()) if step["op"] == "sketch"}
    return done


def test_every_op_and_variant_has_a_live_test():
    wanted = set(REGISTRY).union(*(variants(op) for op in REGISTRY))
    left = {w for w in wanted - tried() if w not in ELSEWHERE and w.split(".")[0] not in ELSEWHERE}
    assert not left, sorted(left)


def test_every_sketch_entity_has_a_live_test():
    assert {f"sketch.{e}" for e in ENTITY_FIELDS} <= tried() | {"sketch.circle", "sketch.fillet"}


def test_every_mate_type_has_a_live_test():
    assert set(MATE_CASES) == (ENGINE_TYPES | STANDARD_MATES) - {"path"}  # path: UNSUPPORTED_CAPABILITY


def test_what_is_tested_elsewhere_is_really_there():
    assert not {n for n in ELSEWHERE - {"addin"} if n.split(".")[-1] not in LIVE}


@pytest.mark.parametrize("name", list(PLANS))
def test_every_live_case_passes_the_static_checks(name):
    report = dsl.inspect("document: {type: part, mode: new}\nunits: mm\nfeatures:\n" + PLANS[name])
    assert report["valid"], report
