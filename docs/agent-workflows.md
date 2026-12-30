# Working with several role-based agents

The skills describe how different roles use the same FreeCAD MCP server. They do **not** create
agents, grant permissions or enforce approvals. Set those up in your MCP host.

## Roles

| Role | Skill | Typical work | Hands over |
|---|---|---|---|
| Design engineer | `part-design` | Requirements into a part or sheet-metal model, revisions | Saved model, plan, assumptions, verification |
| Assembly engineer | `assembly-integration` | Places parts and fasteners by mates, checks fit and motion | Assembly, open mate or clearance issues |
| Structural designer | `weldment-frames` | Welded frames, trims, gussets, cut lists | Frame model, cut list |
| Analyst | `simulation-fem` | Stress, vibration, buckling, heat | Results with loads, supports and mesh stated |
| Manufacturing engineer | `manufacturing-review` | Reviews a design for a given process, read-only | Risks and proposed changes |
| CAM programmer | `cam-manufacturing` | Stock, tools, operations, G-code | Program, its check, what is left to simulate |
| Drafter | `drawing-release` | Views, dimensions, tables, exports | Drawing package, missing title-block data |
| Quality | `quality-validation` | Compares a model with criteria or a reference | Pass or fail per criterion, with evidence |
| CAD administrator | `cad-administration` | Add-ons, settings, batch exports, memory | What was changed |

All of them write plans the way [`cad-plans`](dsl.md) describes, and follow the same order:

1. `execute_cad_plan` for anything that creates or changes a model;
2. `run_batch` for reads and chained calls;
3. a single tool for one isolated question;
4. `execute_python` only for a gap the others cannot fill, after naming it.

## Example of a gated handoff

1. **Intake** records source files, units, material, tolerances, output folder and who approves.
   Missing values are asked for, not invented.
2. **Design** builds the model with a plan, and records the plan, the execution id and the
   verification.
3. **Manufacturing** and **analysis** review it read-only. Changes go back to design.
4. **Assembly** integrates the parts and lists open questions of fit and motion.
5. **Drafting** makes the drawing package and flags missing controlled data.
6. **Quality** checks every criterion and shows the evidence.
7. **A person** approves the release.

## Several agents on one FreeCAD

* **Each server process keeps its own current document.** Two agents, each with its own server, can
  work in different documents of the same FreeCAD: one activating a document does not move the other.
* **Operations run one after another**, because FreeCAD has one main thread. Nothing is lost, but a
  long job makes the others wait.
* **Do not let two agents change the same document at once.** Nothing merges their work.
* **Agents that share one server process** share its current document. Give each its own document in
  one plan or batch, not through separate calls that activate in turn.
* **Memory:** idle, saved documents are closed when memory runs low, but not those another server used
  within the last 15 minutes. Unsaved documents are listed in `state.memory.needs_confirmation`, and
  only the user can approve saving them (`manage_memory`).
* **A person at the window** can keep working. Their undo list shows each call as one step. An open
  task dialog blocks changes until it is closed.

Keep reviewers read-only through your host's tool policy where that matters: a skill is not a
security boundary. `execute_python` runs any code; `FREECAD_MCP_ALLOW_EXEC=false` switches it off.

## How skills reach each client

| Route | Clients | What happens |
|---|---|---|
| Skills over MCP (`skills/list`, `skill://` resources) | VS Code Copilot, fast-agent, MCP Inspector | The host finds and loads them itself. |
| Native skill folders, written by `freecad-mcp install` | Claude Code, Codex | Installed as `freecad-<name>` and triggered by their description. A re-run updates them and never overwrites a file you edited. |
| MCP prompts with an optional `task` | Claude Code and hosts that show prompts | `/mcp__freecad__<skill>` |
| Server instructions and `get_skill` | Every client | The instructions carry the routing order and the catalogue; `get_skill(name)` loads one. |
