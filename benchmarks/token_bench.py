"""Token cost of the bracket: one call per step, one Python script, or one CAD plan.

    uv run python benchmarks/token_bench.py --approx         # characters / 4, offline
    uv run --group bench python benchmarks/token_bench.py    # Claude's count_tokens endpoint

Counts the calls and answers ``run_live.py`` recorded in ``results/live.json``, replayed the way
an agent loop sends them: every request carries the tool definitions and the whole history.

* ``call_tokens``: what the model writes.
* ``result_tokens``: what it reads back.
* ``billed_input``: input summed over all requests, without prompt caching.

Not counted: thinking, text between calls, and retries.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import scenarios  # noqa: E402

DEFAULT_MODEL = "claude-opus-5-6"
COLUMNS = ("approach", "seconds", "calls", "call_tokens", "result_tokens", "billed_input")


def tool_definitions() -> list[dict]:
    from freecad_mcp.server import mcp

    tools = asyncio.run(mcp.list_tools())
    return [
        {"name": t.name, "description": t.description or "", "input_schema": t.input_schema} for t in tools
    ]


def transcript(calls: list[dict]) -> list[list[dict]]:
    """The messages of each request, and in between those with only the call added."""
    messages: list[dict] = [{"role": "user", "content": scenarios.PROMPT}]
    out = [list(messages)]
    for n, call in enumerate(calls):
        use = {"type": "tool_use", "id": f"toolu_{n:02d}", "name": call["tool"], "input": call["input"]}
        text = json.dumps(call["result"], ensure_ascii=False)
        answer = {"type": "tool_result", "tool_use_id": use["id"], "content": text}
        messages.append({"role": "assistant", "content": [use]})
        out.append(list(messages))
        messages.append({"role": "user", "content": [answer]})
        out.append(list(messages))
    return out


def api_counter(model: str):
    import anthropic

    client = anthropic.Anthropic()

    def count(messages: list[dict], tools: list[dict]) -> int:
        return client.messages.count_tokens(model=model, messages=messages, tools=tools).input_tokens

    return count


def approximate(messages: list[dict], tools: list[dict]) -> int:
    return round(len(json.dumps([messages, tools], ensure_ascii=False)) / 4)


def measure(name: str, run: dict, count, tools: list[dict]) -> dict:
    sizes = [count(messages, tools) for messages in transcript(run["calls"])]
    requests, with_call = sizes[::2], sizes[1::2]
    return {
        "approach": name,
        "seconds": run["seconds"],
        "calls": len(run["calls"]),
        "call_tokens": sum(b - a for a, b in zip(requests, with_call)),
        "result_tokens": sum(b - a for a, b in zip(with_call, requests[1:])),
        "billed_input": sum(requests),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--approx", action="store_true", help="characters / 4 instead of the API")
    parser.add_argument("--recorded", type=Path, default=HERE / "results" / "live.json")
    args = parser.parse_args(argv)
    recorded = json.loads(args.recorded.read_text(encoding="utf-8"))
    count = approximate if args.approx else api_counter(args.model)
    tools = tool_definitions()
    rows = [measure(name, run, count, tools) for name, run in recorded["runs"].items()]
    how = "characters / 4, not a tokenizer" if args.approx else f"count_tokens, {args.model}"
    place = "window" if recorded["window"] else "headless"
    print(f"FreeCAD {recorded['freecad']} ({place}); tokens: {how}")
    print(
        f"{len(tools)} tool definitions, about {rows[0]['billed_input'] // (rows[0]['calls'] + 1)} per request\n"
    )
    print("| " + " | ".join(COLUMNS) + " |\n|" + "---|" * len(COLUMNS))
    for row in rows:
        print("| " + " | ".join(str(row[c]) for c in COLUMNS) + " |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
