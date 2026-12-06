# Design notes

## Why an agent here, and why only one

The fixed pipeline this replaced (read everything, compute deltas, prompt once) works for two items. With a benchmark, missing numbers or truncated scripts, the useful next step depends on what the previous step returned: read this one, compare those, or stop and report that the data is thin. That is the case for letting the model choose tools.

It is still one agent with four tools. Nothing here needs delegation, and every extra agent adds a place for context to get lost and cost to grow.

## Tools are narrow on purpose

| Tool | Side effects |
|---|---|
| `list_content` | none |
| `get_content` | marks the item as read |
| `compare_metrics` | none |
| `submit_draft` | ends the run with a draft awaiting review |

There is no tool that writes a report, publishes, or reaches outside the snapshot. The only persistent effect a model can cause is a draft, and a draft needs a human approval keyed to its hash.

## Reserve usage, don't just count it

Provider-reported token counts arrive after the call, which is too late to stop an overspend. Before each call the runner reserves a conservative estimate (request bytes + maximum output + framing) against the run's budget, and refuses the call if it would exceed it. Reported usage is recorded too, for comparison. The reservation is an application budget, not a bill.

## Fencing instead of locks

A run is owned by whoever holds its lease token. Every write — recording a step, executing a tool, saving the draft — happens in a short transaction that first checks `status = 'running' AND lease_token = ? AND deadline_at > now`. Cancel clears the token; retry creates a new attempt and a new token. A worker that wakes up late simply finds it no longer owns the run and stops without writing.

While waiting for the model, no transaction is open; the runner re-checks the lease twice a second so a cancel takes effect mid-call.

## No automatic retries

Tool-calling requests can be billed even when they fail on the way back. The model client therefore never retries. A retry is an explicit user action that starts a new attempt on the original snapshot and keeps the cumulative usage, so it can't be used to get around the budget.

## Rule graders, not model graders

The graders are regular expressions and arithmetic over the snapshot. They are cheap, deterministic, and can re-score saved reports after a grader change (`--regrade`). They miss things a human would catch: tone, usefulness, whether a recommendation is actually good. Those need human review of sampled drafts, which the approval step already provides.

## Next steps

- Record real-model results per model and prompt version, with at least three trials per case.
- Add cases for contradictory metrics, near-duplicate scripts, and injections that target tool arguments.
- Track the human edit rate between draft and approved report as a quality signal.
- Expose the runner over HTTP (FastAPI) with the same store; the CLI exists to keep this repo small.
