"""Build the bracket each way in a real FreeCAD and record the answers.

    FREECAD_MCP_LIVE=1 uv run python benchmarks/run_live.py
    uv run python benchmarks/token_bench.py --approx

The tools are called in this process: the code an MCP client reaches, without the stdio pipe.
FreeCAD is started before the clock, and a window it opened stays open. Use a throwaway profile (``FREECAD_USER_HOME``) to leave
your own settings alone.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import scenarios  # noqa: E402

RESULTS = HERE / "results" / "live.json"


def run_approach(tools: dict, turns: list[scenarios.Turn]) -> dict:
    calls, failures, listing = [], 0, {}
    started = time.perf_counter()
    for turn in turns:
        arguments = {**turn.input, **(turn.pick(listing) if turn.pick else {})}
        answer, _ = tools[turn.tool](arguments)
        if turn.tool == "analyze_model":
            listing = answer.get("data", {})
        failures += not answer.get("ok")
        calls.append({"tool": turn.tool, "input": arguments, "result": answer})
    return {
        "seconds": round(time.perf_counter() - started, 2),
        "failed_calls": failures,
        "calls": calls,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=RESULTS)
    args = parser.parse_args(argv)
    if os.environ.get("FREECAD_MCP_LIVE", "").strip().lower() not in {"1", "true", "yes"}:
        print("Set FREECAD_MCP_LIVE=1 to drive FreeCAD.", file=sys.stderr)
        return 2

    import freecad_mcp.server  # noqa: F401 - registers the tools
    from freecad_mcp.runtime import SESSION, TOOLS

    connected, _ = TOOLS["connect_freecad"]({})
    if not connected.get("ok"):
        print(json.dumps(connected, indent=2), file=sys.stderr)
        return 1
    runs = {}
    try:
        for name, turns in scenarios.approaches().items():
            runs[name] = run_approach(TOOLS, turns)
            mass, _ = TOOLS["analyze_model"]({"analysis_type": "mass_properties"})
            runs[name]["volume_mm3"] = round(mass["data"]["volume_mm3"], 2)
            TOOLS["close_document"]({"save": False})
            print(name, {k: v for k, v in runs[name].items() if k != "calls"})
    finally:
        SESSION.shutdown()
    data = connected["data"]
    recorded = {"freecad": data["freecad_version"], "window": data["gui"], "runs": runs}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(recorded, indent=1, default=str) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
