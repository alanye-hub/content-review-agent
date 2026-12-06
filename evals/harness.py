"""Run eval cases through the real agent loop, each against a throwaway database."""

from __future__ import annotations

import json
import tempfile
from dataclasses import asdict
from pathlib import Path

from evals.graders import grade, trace_metrics
from review_agent.runner import PROMPT_VERSION, execute_run
from review_agent.schemas import RunLimits
from review_agent.store import Store

CASES_FILE = Path(__file__).with_name("cases.json")


def load_cases(names: list[str] | None = None) -> list[dict]:
    cases = json.loads(CASES_FILE.read_text("utf-8"))
    if names:
        unknown = set(names) - {c["name"] for c in cases}
        if unknown:
            raise SystemExit(f"unknown case(s): {', '.join(sorted(unknown))}")
        cases = [c for c in cases if c["name"] in names]
    return cases


def materialize(case: dict) -> list[dict]:
    items = []
    for item in case["items"]:
        item = dict(item)
        item["text"] = item["text"] * item.pop("repeat", 1)
        items.append(item)
    return items


async def run_case(case: dict, model, trial: int = 1) -> dict:
    with tempfile.TemporaryDirectory(prefix="review-eval-") as tmp:
        store = Store(Path(tmp) / "eval.db")
        run_id = store.create_run(
            f"eval-{case['name']}-{trial}",
            case["goal"],
            materialize(case),
            RunLimits(**case.get("limits", {})),
        )
        token = store.claim(run_id)
        assert token is not None
        await execute_run(store, model, run_id, token)
        return store.get(run_id)


def _result(case: dict, trial: int, run: dict) -> dict:
    grades = grade(case, run)
    return {
        "case": case["name"],
        "trial": trial,
        "passed": all(g.passed for g in grades),
        "status": run["status"],
        "error": run["error"],
        "grades": [asdict(g) for g in grades],
        "metrics": trace_metrics(run),
        "run": run,
    }


def summarize(results: list[dict]) -> dict:
    by_grader: dict[str, list[bool]] = {}
    by_case: dict[str, list[bool]] = {}
    for r in results:
        by_case.setdefault(r["case"], []).append(r["passed"])
        for g in r["grades"]:
            by_grader.setdefault(g["name"], []).append(g["passed"])
    n = len(results) or 1
    return {
        "trials": len(results),
        "pass_rate": round(sum(r["passed"] for r in results) / n, 3),
        "cases_passing_all_trials": sum(all(v) for v in by_case.values()),
        "cases": len(by_case),
        "grader_pass_rate": {k: round(sum(v) / len(v), 3) for k, v in by_grader.items()},
        "avg_turns": round(sum(r["metrics"]["turns"] for r in results) / n, 2),
        "avg_latency_ms": round(sum(r["metrics"]["latency_ms"] for r in results) / n),
        "avg_reported_tokens": round(sum(r["metrics"]["reported_tokens"] for r in results) / n),
        "tool_errors": sum(r["metrics"]["tool_errors"] for r in results),
    }


async def evaluate(cases: list[dict], model_factory, repeat: int = 1) -> dict:
    results = []
    name = ""
    for case in cases:
        for trial in range(1, repeat + 1):
            model = model_factory()
            name = model.name
            results.append(_result(case, trial, await run_case(case, model, trial)))
    return {
        "model": name,
        "prompt_version": PROMPT_VERSION,
        "summary": summarize(results),
        "results": results,
    }


def regrade(report: dict) -> dict:
    """Re-score saved runs with the current graders. Never calls a model."""
    cases = {c["name"]: c for c in load_cases()}
    results = [_result(cases[r["case"]], r["trial"], r["run"]) for r in report["results"]]
    return {**report, "summary": summarize(results), "results": results}
