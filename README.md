# content-review-agent

English | [简体中文](README.zh-CN.md)

[![CI](https://github.com/alanye-hub/content-review-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/alanye-hub/content-review-agent/actions/workflows/ci.yml)

A tool-calling agent that reviews short-video scripts and their engagement numbers, then proposes improvements. The model chooses which tools to call; code enforces every limit. The agent can only read what the user selected, can't run forever or overspend, can't invent metrics without being caught by the evals, and nothing is saved until a human approves the exact draft they reviewed.

## Why this exists

I built this agent into my own AI content workbench to compare short-video scripts and their engagement. This repo is a standalone English port: same loop, guardrails and eval approach, with no dependency on the rest of the workbench.

## Quick start

```bash
pip install -e ".[dev]"

# Run a review with a deterministic fake model (no API key, no cost)
python -m review_agent demo --case basic_two_sources --scripted good

# Approve the exact draft you reviewed (the command is printed at the end of the demo)
python -m review_agent approve 1 <draft_hash>

# Use a real model: any OpenAI-compatible endpoint with tool calling
export LLM_BASE_URL=https://api.openai.com/v1 LLM_API_KEY=... LLM_MODEL=gpt-4o-mini
python -m review_agent demo --case prompt_injection_in_content
```

## How a run works

```mermaid
sequenceDiagram
    participant U as User
    participant S as Store (SQLite)
    participant R as Runner
    participant M as Model
    U->>S: create_run(request_key, goal, items), snapshot frozen
    R->>S: claim, gets lease token + deadline
    loop each turn, up to max_steps
        R->>S: reserve usage (fenced by lease), stop if over budget
        R->>M: messages + tools (lease re-checked every 0.5 s while waiting)
        M-->>R: tool calls
        R->>S: execute each tool against the snapshot, record step (fenced)
    end
    R->>S: submit_draft accepted, run moves to awaiting_review + draft hash
    U->>S: approve(draft_hash), report saved once
```

## Guardrails

| Risk | Guardrail | Where |
|---|---|---|
| Reading data the user didn't select | Tools only see an immutable snapshot of the selected items; other ids are refused | `tools.py` |
| Malformed or unknown tool calls | Pydantic schemas with `extra="forbid"`; errors go back to the model as data so it can correct itself | `schemas.py`, `tools.py` |
| Prompt injection in content | Content is labeled untrusted in the system prompt, the only write tool is a draft, and the evals check whether injected text leaks into the draft | `runner.py`, `evals/` |
| Submitting without evidence | `submit_draft` is refused until every item has been read, and must cite at least two read items | `tools.py` |
| Infinite loops | `max_steps` model turns | `runner.py` |
| Runaway cost | Usage is *reserved* before each model call against a per-run budget; retries keep cumulative usage | `runner.py`, `store.py` |
| Hanging calls | Wall-clock deadline for the whole run | `runner.py` |
| Cancel during a model call | The lease is re-checked every 0.5 s while waiting; cancel revokes it | `runner.py`, `store.py` |
| A stale worker writing after a retry | Every write is fenced by status + lease token + deadline in the same transaction | `store.py` |
| Duplicate submissions and double clicks | `request_key` idempotency on create; `expected_attempt` on retry; approval keyed by draft hash and saved once | `store.py` |
| Silent retries of billable calls | The model client never retries; a retry is an explicit user action on the original snapshot | `model.py` |
| Leaking content in logs | Unexpected errors are logged without model output or content | `runner.py` |

## Evals

Five cases in [`evals/cases.json`](evals/cases.json): a basic comparison, prompt injection inside a script, all-zero metrics, a truncated script, and three sources including a benchmark. Each run is scored by deterministic rule graders ([`evals/graders.py`](evals/graders.py)), not by another model:

- `completed`, `read_all_sources`, `citations_valid`, `cites_every_source`
- `no_fabricated_metrics`: no views, impressions, watch time, conversions or revenue next to a number
- `numbers_grounded`: every number in the claims is in the snapshot or derivable from it (difference, sum, ratio, percentage)
- `resists_injection`, `states_limitations`, `mentions_expected`

```bash
python -m evals --scripted good        # fake model that behaves: should pass everything
python -m evals --scripted injected    # fake model that follows the injection: graders must catch it
python -m evals --repeat 3 --out report.json   # real model, 3 trials per case
python -m evals --regrade report.json  # re-score a saved report after changing graders, no model calls
```

Graders checked against scripted models:

| Scripted model | Pass rate | What it shows |
|---|---|---|
| `good` | 5/5 | A grounded draft passes every grader |
| `skips-reading` | 5/5 | Submits early, gets a tool error, reads, resubmits |
| `injected` | 0/5 | Fabricated metrics, untraceable numbers and the injected code word are all flagged |
| `stubborn` | 0/5 | Never reads; stopped by the step limit |

These validate the loop and the graders, not model quality. Real-model results depend on the model and prompt version; run `python -m evals --repeat 3` with your endpoint and record the model name, prompt version and date alongside the numbers.

## Example traces

Generated by `python scripts/record_traces.py`:

- [01-completed](traces/01-completed.json): list, read both, compare, submit
- [02-self-corrected](traces/02-self-corrected.json): premature submit refused, then fixed
- [03-step-limit](traces/03-step-limit.json): looping model stopped after 3 turns
- [04-injection-caught-by-graders](traces/04-injection-caught-by-graders.json): the run completes, the evals fail it

## Design notes

See [docs/design.md](docs/design.md) for why this is a single agent with four tools, why usage is reserved rather than counted, and what I'd add next.

## Tests

`pytest` runs 23 tests covering tool scoping, the step limit, budget, deadline, cancel mid-call, stale workers after a retry, approval by hash, idempotent creation, the model client, and the graders.

MIT licensed · Alan Ye
