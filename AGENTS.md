# AGENTS.md: developing the FreeCAD MCP server

This guide is for humans and coding agents changing this repository. For *using* the server, see
`README.md` and the skills in `src/freecad_mcp/skills/`.

## What this is

A Python MCP server (`mcp` SDK 2.x, `MCPServer`) that drives FreeCAD 1.0 and later. Its purpose is
**fewer agent round trips and fewer tokens**:

* one `execute_cad_plan` call builds a part, or a whole project of parts, assemblies and drawings;
* one `run_batch` call chains reads;
* `execute_python` is the last resort.

```
MCP client ──stdio── server process (uv) ──localhost socket + token── bridge inside FreeCAD
                     tools/ dsl/ execution/                           cad/ on FreeCAD's main thread
```

## Layout

```
src/freecad_mcp/
  server.py        registers the tools, prompts and skills; the stdio entry point
  runtime.py       the @tool decorator (envelope, memory check), SESSION, TOOLS
  tools/           every MCP tool, one module per area; docstrings are what the model reads
  cli.py           `freecad-mcp`: no args = stdio server; install | uninstall | doctor | skills | addon
  config.py        Config dataclass + FREECAD_MCP_* env map
  memory.py        memory guard: probes, ledger, cross-process leases, release policy
  bridge/          client.py + launcher.py (server side), host.py + startup.py (inside FreeCAD), protocol.py
  addon/           the small FreeCAD add-on that loads this package's bridge
  cad/             runs inside FreeCAD: table.py (what may be called), session, selection, ops/ per domain
  dsl/             plan language: parser, expand (generators), schema, normalizer, planner, geometry
                   (static checks), registry + ops_*.py (ops), compiler, steps, project, layout, describe
  execution/       runner (one bridge call per step, checkpoints, resume, failure scan), project runner
  skills/          role skills in department folders (SKILL.md + references/)
  installer/       client registration (clients.py), native skill copies (skills.py), the add-on (addon.py)
scripts/           install.ps1 / install.sh (one-liners), gen_tool_docs.py, gen_skill_refs.py
tests/             offline suite; tests/integration/ drives a real FreeCAD
benchmarks/        tokens and time of one part built four ways
```

## Invariants (do not break)

1. **FreeCAD's API runs on its main thread only.** Everything in `cad/` is called through the bridge,
   which queues onto that thread. A task that timed out may still run: report `TASK_RUNNING`, never
   send it again.
2. **`cad/`, `bridge/` and `util/` use only the standard library and FreeCAD.** They run in FreeCAD's
   own Python. No module-level `import FreeCAD`: use `session.app()` and `session.gui()`. The whole
   package must import without FreeCAD, and a test enforces both.
3. **stdout is the MCP transport.** Never `print` in server code; log to the file logger.
4. **Existing tools are a contract.** Names, required arguments and output keys never change. Add
   optional arguments or new tools. `tests/test_tool_surface.py` pins the surface and the size of the
   tool listing, which every request pays for.
5. **Plans only call the fixed target table.** No code generation and no `getattr` on user strings.
   `dsl/steps.TARGETS` and `cad/table.py` must agree (a parity test enforces this).
6. **`plan_id` stability.** Do not add fields to `DocumentSpec` or change how nodes hash, or resume
   breaks for existing plans. `tests/test_plan_id_golden.py` pins the ids.
7. **Never discard unsaved user work.** The memory guard and the project runner close only saved
   documents. Saving needs the user's approval, unless `memory_save_policy=auto` is set.
8. **A check may never cost a good plan.** `dsl/geometry.py` reports only what cannot possibly build.
   Anything uncertain is left to FreeCAD. A successful build makes no extra bridge calls.
9. **What FreeCAD cannot do is said, not faked.** Raise `UNSUPPORTED_CAPABILITY` with the reason and
   the nearest alternative, and add it to `docs/capability-matrix.md`.
10. **Skill files are at most 200 lines** and open with the routing ladder: `execute_cad_plan` →
    `run_batch` → a single tool → `execute_python` (last resort).
11. **Installers and live tests never touch a real home or FreeCAD profile.** Installers are linted
    locally and run end to end only in CI. Live tests use `FREECAD_MCP_TEST_PROFILE`.

## Units and numbers

Inside, lengths are **millimetres** and angles are **degrees**, FreeCAD's own units. The tool boundary
converts. Face, edge and vertex numbers are FreeCAD's and start at 1 (`6` = `Face6`). Front is −Y, top
is +Z, right is +X.

## Common changes

### Add a tool

1. Write the logic as a plain function `(session, ...) -> dict` in `cad/ops/<domain>.py`.
2. List it in `cad/table.py`.
3. Add the tool in `tools/<area>.py` with `@tool`, calling `Operations(SESSION, "<domain>")`. Keep the
   docstring short: it is sent with every request.
4. Add the name to `tests/test_tool_surface.py`, and to the README tool tables.
5. Run `uv run python scripts/gen_tool_docs.py`.
6. Add a live test.

### Add a plan op

1. Model and compiler go in the fitting `dsl/ops_*.py`: a `FeatureBase` subclass, a `_compile_*`
   function returning `OpCall`s, and an `OpSpec` in `specs()`. A new module goes into
   `registry.EXTRA_MODULES`.
2. Add a new call target to `dsl/steps.TARGETS` and `cad/table.py`.
3. Add an example and the group in `dsl/describe.py`.
4. **Add a live case to `tests/integration/op_cases.py`**, one per variant, with the volume it must
   end with. `tests/test_op_coverage.py` fails without it.
5. Run `uv run python scripts/gen_skill_refs.py`.

### Change a skill

* Edit `src/freecad_mcp/skills/<department>/<name>/SKILL.md`. The frontmatter `name` must equal the
  directory name and stay unique.
* One skill per role. Plan syntax lives only in `cad-plans`; a role skill adds its workflow and
  hand-offs.
* Keep the YAML examples valid: the offline suite checks them, and the live suite builds them.
* Do not edit `cad-plans/references/*.md` by hand; they are generated.

### Add an MCP client to the installer

1. Add a `Client` entry in `installer/clients.py`: detection, config path per scope, key path.
2. If the client loads skills from disk, add its folder to `installer/skills.py`.
3. Test it in `tests/test_installer.py` against an environment rooted in `tmp_path`.
4. Add its config file to `scripts/ci_check_install.py` if CI should check it.

## Commands

```bash
uv sync                                    # runtime + dev group
uv run pytest                              # offline suite (no FreeCAD needed)
uv run ruff check .
uv run ruff format --check .
uv run python scripts/gen_tool_docs.py     # after changing a tool signature or docstring
uv run python scripts/gen_skill_refs.py    # after changing a plan op
uv run freecad-mcp doctor                  # environment check
```

Live tests start their own FreeCAD and need a profile folder of their own:

```bash
export FREECAD_MCP_LIVE=1
export FREECAD_MCP_TEST_PROFILE=/tmp/fc-profile   # an empty folder; add-ons installed there are kept
export FREECAD_MCP_MODE=headless                  # or gui
uv run pytest -m live
```

Sheet-metal and fastener tests skip themselves until those add-ons are in that profile.

## Testing

* Offline tests use `tests/fakes.py`, which stands in for the bridge. Geometry is not faked: what
  depends on FreeCAD's kernel belongs in a live test.
* A live test checks volumes, positions and files, not only `ok`.
* Run live tests headless **and** in a window. Pictures, TechDraw and add-ons differ between them.

## Style

* Ruff configuration is in `pyproject.toml`: line length 110, complexity limit 15. Split helpers
  instead of adding `noqa: C901`.
* Errors are `ToolError(code, message, hint=...)`. Codes are stable and upper case, and a hint names
  the next action.
* Commit messages are imperative and short ("Add project runner").
