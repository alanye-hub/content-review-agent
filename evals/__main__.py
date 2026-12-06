"""python -m evals [--scripted NAME] [--case NAME] [--repeat N] [--out FILE] [--regrade FILE]

Without --scripted, uses a real OpenAI-compatible model from LLM_BASE_URL,
LLM_API_KEY and LLM_MODEL.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from evals.harness import evaluate, load_cases, regrade
from review_agent.model import OpenAICompatibleModel
from review_agent.scripted import SCRIPTED


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline evals for the content review agent")
    parser.add_argument("--scripted", choices=sorted(SCRIPTED), help="use a fake model")
    parser.add_argument("--case", action="append", help="run only this case (repeatable)")
    parser.add_argument("--repeat", type=int, default=1, help="trials per case")
    parser.add_argument("--out", type=Path, help="write the full report as JSON")
    parser.add_argument("--regrade", type=Path, help="re-score a saved report, no model calls")
    args = parser.parse_args()

    if args.regrade:
        report = regrade(json.loads(args.regrade.read_text("utf-8")))
    else:
        factory = SCRIPTED[args.scripted] if args.scripted else OpenAICompatibleModel
        report = asyncio.run(evaluate(load_cases(args.case), factory, args.repeat))

    print(f"model {report['model']} · prompt {report['prompt_version']}\n")
    print(f"{'case':<36}{'result':<8}{'turns':>6}{'tools':>7}{'errors':>8}  failed graders")
    for r in report["results"]:
        m = r["metrics"]
        failed = "; ".join(f"{g['name']} ({g['detail']})" for g in r["grades"] if not g["passed"])
        print(
            f"{r['case'] + ' #' + str(r['trial']):<36}{'PASS' if r['passed'] else 'FAIL':<8}"
            f"{m['turns']:>6}{m['tool_calls']:>7}{m['tool_errors']:>8}  {failed}"
        )
    s = report["summary"]
    print(
        f"\npass rate {s['pass_rate']:.0%} over {s['trials']} trial(s) · "
        f"{s['cases_passing_all_trials']}/{s['cases']} cases pass every trial · "
        f"avg {s['avg_turns']} turns"
    )
    print("by grader: " + ", ".join(f"{k} {v:.0%}" for k, v in s["grader_pass_rate"].items()))
    if args.out:
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
        print(f"report written to {args.out}")
    return 0 if s["pass_rate"] == 1 else 1


if __name__ == "__main__":
    sys.exit(main())
