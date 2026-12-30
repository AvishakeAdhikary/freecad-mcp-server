# Benchmarks

The mounting plate in [`examples/plans/bracket.yaml`](../examples/plans/bracket.yaml), built four
ways in a real FreeCAD:

| Approach | What the agent sends |
|---|---|
| `individual_calls` | 14 tool calls: one per modelling step, plus three `analyze_model` calls to find face and edge numbers |
| `execute_python` | one call with a FreeCAD Python script |
| `cad_plan` | one `execute_cad_plan` call with the YAML plan |
| `cad_plan_with_inspect` | `inspect_cad_plan` first, then `execute_cad_plan` |

## Result

FreeCAD 26.3.0 with a window, Windows 11. All four built the same part (37 390.66 mm³) with no
failed call. The recording is [`results/live.json`](results/live.json).

| approach | seconds | calls | call tokens | result tokens | billed input |
|---|---|---|---|---|---|
| `individual_calls` | 0.73 | 14 | ~550 | ~1,821 | ~215,600 |
| `execute_python` | 0.36 | 1 | ~500 | ~97 | ~27,000 |
| `cad_plan` | 1.01 | 1 | ~390 | ~123 | ~26,900 |
| `cad_plan_with_inspect` | 0.99 | 2 | ~780 | ~416 | ~41,500 |

* `call tokens` are what the model writes, `result tokens` what it reads back.
* `billed input` adds up the input of every request without prompt caching. Each request carries
  the tool definitions (about 14,400 tokens) and the whole history so far.
* Tokens here are **characters / 4, an estimate and not a tokenizer**. Run without `--approx` to
  count with Claude's `count_tokens` endpoint, which needs credentials and sends it the transcript.
* The seconds are one run, measured inside the server: FreeCAD's own work, not the model's
  thinking. With 14 calls, the 13 extra trips to the model take far longer than FreeCAD does.
* Not counted: thinking, text between calls, and retries.

A script costs about as much as a plan. What the plan adds: it is checked before FreeCAD changes
anything, its dimensions stay linked to named parameters, edges are chosen by meaning, and when a
step fails the finished steps stay and the run resumes from there.

## Run it

```bash
FREECAD_MCP_LIVE=1 uv run python benchmarks/run_live.py       # drives FreeCAD, records the answers
uv run python benchmarks/token_bench.py --approx              # offline estimate
uv run --group bench python benchmarks/token_bench.py         # Claude's count_tokens
```

Set `FREECAD_USER_HOME` to an empty folder to keep the run out of your own FreeCAD profile.
In the individual calls, a face or edge number comes from the listing read just before, by a fixed
rule such as "the largest face that looks up".
