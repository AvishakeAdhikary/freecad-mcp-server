"""Plans and tools only make calls the operations in ``cad/ops`` accept.

The server and the code inside FreeCAD are linked by names and keyword arguments only, so this
is where a renamed argument shows up before a user meets it.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from freecad_mcp import dsl
from freecad_mcp.cad import steps as cad_steps
from freecad_mcp.cad import table
from freecad_mcp.dsl import project
from freecad_mcp.dsl.describe import EXAMPLES, GROUPS
from freecad_mcp.dsl.registry import REGISTRY
from freecad_mcp.dsl.steps import TARGETS

ROOT = Path(__file__).resolve().parents[1]
PLANS = sorted((ROOT / "examples" / "plans").glob("*.yaml"))


def signature(target: str) -> inspect.Signature:
    return inspect.signature(table.lookup(target))


def check(steps) -> int:
    count = 0
    for step in steps:
        for call in step.calls:
            kwargs = dict(call.kwargs)
            try:
                signature(call.target).bind(None, **kwargs)
            except TypeError as exc:
                if "converter" not in str(exc):  # filled in inside FreeCAD
                    raise AssertionError(f"{step.node_id}: {call.target}: {exc}") from None
                signature(call.target).bind(None, **{**kwargs, "converter": None})
            count += 1
    return count


@pytest.mark.parametrize("target", sorted(table.names()))
def test_every_operation_exists_and_loads_without_freecad(target):
    assert next(iter(signature(target).parameters)) == "session"


def test_operations_outside_the_table_are_unreachable():
    for target in ("documents.doc", "os.system", "documents", "documents.__class__", "features.Path"):
        with pytest.raises(KeyError):
            table.lookup(target)


def test_read_only_operations_are_in_the_table():
    assert table.names() >= table.READ_ONLY
    assert table.names() >= cad_steps.REPORTED


def test_every_op_is_documented_grouped_and_has_an_example():
    grouped = [op for ops in GROUPS.values() for op in ops]
    assert sorted(grouped) == sorted(REGISTRY) == sorted(EXAMPLES)


@pytest.mark.parametrize("op", sorted(EXAMPLES))
def test_the_example_of_every_op_compiles_to_accepted_calls(op):
    types = REGISTRY[op].doc_types
    kind = "part" if "part" in types else sorted(types)[0]
    head = f"document: {{type: {kind}, mode: active}}\nunits: mm\nfeatures:\n"
    ir = dsl.normalize(dsl.load_plan(head + "  - " + EXAMPLES[op] + "\n"))
    from freecad_mcp.dsl.compiler import compile_plan

    steps = compile_plan(ir)
    assert check(steps) >= 1
    assert {c.target for s in steps for c in s.calls} <= set(TARGETS)


@pytest.mark.parametrize("path", PLANS, ids=lambda p: p.stem)
def test_example_plans_compile_to_accepted_calls(path):
    raw, base = project.load_source(str(path))
    if project.is_project(raw):
        for document in project.prepare_project(raw, base).documents:
            assert check(document.steps)
    else:
        assert check(dsl.prepare(raw)[1])


def _tool_calls():
    """Every ``module.operation(SESSION, ...)`` written in ``tools/``."""
    for path in sorted((ROOT / "src" / "freecad_mcp" / "tools").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        modules = {
            node.targets[0].id: node.value.args[1].value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and getattr(node.value.func, "id", "") == "Operations"
        }
        for node in ast.walk(tree):
            func = getattr(node, "func", None)
            if (
                isinstance(node, ast.Call)
                and isinstance(func, ast.Attribute)
                and getattr(func.value, "id", None) in modules
            ):
                target = f"{modules[func.value.id]}.{func.attr}"
                yield pytest.param(target, node, id=f"{path.stem}:{node.lineno}:{target}")


@pytest.mark.parametrize(("target", "node"), list(_tool_calls()))
def test_every_tool_calls_an_operation_with_arguments_it_accepts(target, node):
    params = signature(target).parameters
    names = {k.arg for k in node.keywords if k.arg} - {"timeout"}
    if not any(p.kind is p.VAR_KEYWORD for p in params.values()):
        assert names <= set(params), f"{target} does not take {sorted(names - set(params))}"
    positional = [p for p in params.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    if not any(isinstance(a, ast.Starred) for a in node.args):
        assert len(node.args) <= len(positional)
        if all(k.arg for k in node.keywords):  # no **options
            given = {p.name for p in positional[: len(node.args)]} | names
            needed = {n for n, p in params.items() if p.default is p.empty and p.kind not in (2, 4)}
            assert needed <= given, f"{target} also needs {sorted(needed - given)}"
