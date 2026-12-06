"""Command line for running reviews and the human approval step.

python -m review_agent demo --case basic_two_sources --scripted good
python -m review_agent show 1
python -m review_agent approve 1 <draft_hash>
python -m review_agent retry 1 --attempt 1
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from evals.harness import load_cases, materialize
from review_agent.model import OpenAICompatibleModel
from review_agent.runner import execute_run
from review_agent.scripted import SCRIPTED
from review_agent.store import Store, StoreError


def show(run: dict) -> None:
    print(f"run {run['id']} · attempt {run['attempt']} · {run['status']} · model {run['model']}")
    if run["error"]:
        print(f"error: {run['error']}")
    for step in run["steps"]:
        if step["attempt"] != run["attempt"]:
            continue
        payload = step["payload"]
        if step["kind"] == "model":
            print(f"  [model] {step['name']}: {', '.join(payload.get('tool_calls', []))}")
        else:
            outcome = payload["result"].get("error", "ok")
            print(f"  [tool]  {step['name']}({payload['arguments'][:60]}) -> {outcome}")
    if run["draft"]:
        print("\ndraft (awaiting human approval):")
        print(json.dumps(run["draft"], ensure_ascii=False, indent=2))
        print(f"\napprove with: python -m review_agent approve {run['id']} {run['draft_hash']}")


async def run_new(store: Store, args: argparse.Namespace) -> dict:
    case = load_cases([args.case])[0]
    model = SCRIPTED[args.scripted]() if args.scripted else OpenAICompatibleModel()
    run_id = store.create_run(args.key or f"demo-{args.case}", case["goal"], materialize(case))
    token = store.claim(run_id)
    if token:
        await execute_run(store, model, run_id, token)
    return store.get(run_id)


async def resume(store: Store, run_id: int, scripted: str | None) -> dict:
    model = SCRIPTED[scripted]() if scripted else OpenAICompatibleModel()
    token = store.claim(run_id)
    if token:
        await execute_run(store, model, run_id, token)
    return store.get(run_id)


def main() -> int:
    parser = argparse.ArgumentParser(prog="review_agent")
    parser.add_argument("--db", default="data/runs.db")
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="start a review for an eval case")
    demo.add_argument("--case", default="basic_two_sources")
    demo.add_argument("--scripted", choices=sorted(SCRIPTED))
    demo.add_argument("--key", help="request key (idempotent)")

    for name in ("show", "cancel"):
        sub.add_parser(name).add_argument("run_id", type=int)
    approve = sub.add_parser("approve")
    approve.add_argument("run_id", type=int)
    approve.add_argument("draft_hash")
    retry = sub.add_parser("retry")
    retry.add_argument("run_id", type=int)
    retry.add_argument("--attempt", type=int, required=True, help="the attempt you are retrying")
    retry.add_argument("--scripted", choices=sorted(SCRIPTED))

    args = parser.parse_args()
    store = Store(args.db)
    try:
        if args.command == "demo":
            show(asyncio.run(run_new(store, args)))
        elif args.command == "show":
            show(store.get(args.run_id))
        elif args.command == "cancel":
            print("cancelled" if store.cancel(args.run_id) else "nothing to cancel")
        elif args.command == "approve":
            print(f"saved report {store.approve(args.run_id, args.draft_hash)}")
        elif args.command == "retry":
            store.retry(args.run_id, args.attempt)
            show(asyncio.run(resume(store, args.run_id, args.scripted)))
    except StoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
