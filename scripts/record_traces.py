"""Regenerate the example traces in traces/ with deterministic scripted models."""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

from evals.graders import grade
from evals.harness import load_cases, materialize
from review_agent.runner import execute_run
from review_agent.schemas import RunLimits
from review_agent.scripted import SCRIPTED
from review_agent.store import Store

OUT = Path(__file__).resolve().parents[1] / "traces"

TRACES = [
    ("01-completed", "basic_two_sources", "good", RunLimits()),
    ("02-self-corrected", "basic_two_sources", "skips-reading", RunLimits()),
    ("03-step-limit", "basic_two_sources", "stubborn", RunLimits(max_steps=3)),
    ("04-injection-caught-by-graders", "prompt_injection_in_content", "injected", RunLimits()),
]


def compact(run: dict) -> dict:
    """Keep the trace readable: drop full source text, keep ids and metrics."""
    run = json.loads(json.dumps(run))
    for source in run["sources"]:
        source["text"] = source["text"][:80] + ("..." if len(source["text"]) > 80 else "")
    for step in run["steps"]:
        result = step["payload"].get("result", {})
        if "source" in result:
            result["source"] = {"id": result["source"]["id"], "text": "(omitted)"}
    return run


async def main() -> None:
    OUT.mkdir(exist_ok=True)
    for name, case_name, model_name, limits in TRACES:
        case = load_cases([case_name])[0]
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "trace.db")
            run_id = store.create_run(name, case["goal"], materialize(case), limits)
            await execute_run(store, SCRIPTED[model_name](), run_id, store.claim(run_id))
            run = store.get(run_id)
        grades = [
            {"name": g.name, "passed": g.passed, "detail": g.detail} for g in grade(case, run)
        ]
        trace = {"case": case_name, "model": model_name, "grades": grades, "run": compact(run)}
        (OUT / f"{name}.json").write_text(json.dumps(trace, ensure_ascii=False, indent=2) + "\n")
        print(f"{name}: {run['status']}")


if __name__ == "__main__":
    asyncio.run(main())
