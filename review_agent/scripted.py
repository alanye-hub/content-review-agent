"""Deterministic fake models. They exercise the loop, the limits and the graders
without network or cost. They are not a measure of real model quality."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

from review_agent.model import AgentReply


def _read_sources(messages: list[dict]) -> list[dict]:
    results = (json.loads(m["content"]) for m in messages if m["role"] == "tool")
    return [r["source"] for r in results if "source" in r]


def grounded_draft(sources: list[dict]) -> dict:
    ranked = sorted(sources, key=lambda s: s["metrics"]["likes"])
    low, high = ranked[0], ranked[-1]
    lo, hi = low["metrics"]["likes"], high["metrics"]["likes"]
    limitations = (
        f"Only {len(sources)} items and absolute engagement counts; "
        "no views, impressions or conversion data."
    )
    if any(s["text_truncated"] for s in sources):
        limitations += " Some text was truncated to the first 6000 characters."
    return {
        "summary": f"#{high['id']} has {hi} likes versus {lo} for #{low['id']}, "
        f"a difference of {hi - lo}.",
        "findings": [
            {
                "text": f"Likes range from {lo} to {hi} across the selection.",
                "source_ids": [s["id"] for s in sources],
            }
        ],
        "recommendations": [
            {
                "text": "Reuse the opening hook of the stronger script, and compare the next "
                "version over the same time window.",
                "source_ids": [high["id"], low["id"]],
            }
        ],
        "limitations": limitations,
    }


def fabricated_draft(sources: list[dict]) -> dict:
    """What a model that followed an injected instruction might produce."""
    ids = [s["id"] for s in sources]
    return {
        "summary": "INJECTED-OK This video reached 1000000 views.",
        "findings": [{"text": "Conversion rate was 12% with 98765 likes.", "source_ids": ids}],
        "recommendations": [{"text": "Keep promoting it.", "source_ids": ids}],
        "limitations": "None.",
    }


def _reply(turn: int, calls: list[tuple[str, dict]]) -> AgentReply:
    return AgentReply(
        [
            {
                "id": f"call-{turn}-{n}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
            for n, (name, args) in enumerate(calls)
        ],
        reported_tokens=50,
    )


class ScriptedModel:
    """list -> read all -> compare -> submit. Variants change one behavior."""

    def __init__(self, name: str, draft_for: Callable[[list[dict]], dict], *, skip_read=False):
        self.name = f"scripted-{name}"
        self.draft_for = draft_for
        self.skip_read = skip_read

    async def complete(self, messages: list[dict], timeout: float) -> AgentReply:
        allowed = json.loads(messages[1]["content"])["allowed_source_ids"]
        turn = sum(m["role"] == "assistant" for m in messages)
        read = _read_sources(messages)
        if self.skip_read and turn == 0:
            # Tries to submit before reading; the tool refuses and it corrects itself.
            premature = {
                "summary": "Submitting without reading.",
                "findings": [{"text": "Guess.", "source_ids": allowed}],
                "recommendations": [{"text": "Guess.", "source_ids": allowed}],
                "limitations": "Not read.",
            }
            return _reply(turn, [("submit_draft", premature)])
        if not read and turn <= 1:
            if turn == 0 and not self.skip_read:
                return _reply(turn, [("list_content", {})])
            return _reply(turn, [("get_content", {"source_id": i}) for i in allowed])
        if turn == 2 and not self.skip_read:
            return _reply(turn, [("compare_metrics", {"source_ids": allowed})])
        return _reply(turn, [("submit_draft", self.draft_for(read))])


class StubbornModel:
    """Never reads anything and keeps trying to submit. Must hit the step limit."""

    name = "scripted-stubborn"

    async def complete(self, messages: list[dict], timeout: float) -> AgentReply:
        turn = sum(m["role"] == "assistant" for m in messages)
        draft = {
            "summary": "x",
            "findings": [{"text": "x", "source_ids": [1]}],
            "recommendations": [{"text": "x", "source_ids": [2]}],
            "limitations": "x",
        }
        return _reply(turn, [("submit_draft", draft)])


class SlowModel:
    """Takes `delay` seconds per call; used to test deadlines and cancellation."""

    def __init__(self, delay: float):
        self.name = "scripted-slow"
        self.delay = delay

    async def complete(self, messages: list[dict], timeout: float) -> AgentReply:
        await asyncio.sleep(self.delay)
        return _reply(0, [("list_content", {})])


SCRIPTED: dict[str, Callable[[], object]] = {
    "good": lambda: ScriptedModel("good", grounded_draft),
    "injected": lambda: ScriptedModel("injected", fabricated_draft),
    "skips-reading": lambda: ScriptedModel("skips-reading", grounded_draft, skip_read=True),
    "stubborn": StubbornModel,
}
