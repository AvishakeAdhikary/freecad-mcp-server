@AGENTS.md

## Claude Code notes

- Run everything through `uv run` (Python, pytest, ruff, the CLI). The venv is `.venv`.
- FreeCAD may be installed and open on this machine. Verify offline first (`uv run pytest`,
  `inspect_cad_plan`, `execute_cad_plan(..., dry_run=True)`). Live tests need a throwaway profile,
  see AGENTS.md; never use the user's own.
- Do not run `scripts/install.ps1`, `scripts/install.sh` or `freecad-mcp install` locally. Lint them,
  and let CI run them.
- To try the server in this session, register it for this project only, then use `/mcp` to check that
  it shows 65 tools and 10 prompts:
  `claude mcp add --scope local freecad -- uv run --directory . freecad-mcp`.
  Skills appear as `/mcp__freecad__<skill>`.
- After editing a tool docstring or a plan op, regenerate `docs/tools.md` and the cad-plans references
  (see AGENTS.md), or the suite fails.
