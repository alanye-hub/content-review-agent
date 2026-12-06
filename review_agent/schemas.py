"""Strict schemas for run requests, tool arguments and the draft the agent submits."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

SourceId = Annotated[int, Field(strict=True, gt=0)]

METRICS = ("likes", "shares", "comments", "saves")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RunLimits(Strict):
    max_steps: int = Field(default=8, ge=3, le=12)
    timeout_seconds: int = Field(default=180, ge=1, le=600)
    token_budget: int = Field(default=120_000, ge=5_000, le=250_000)


# --- tool arguments -------------------------------------------------------------


class NoArgs(Strict):
    pass


class GetContentArgs(Strict):
    source_id: SourceId


class CompareArgs(Strict):
    source_ids: list[SourceId] = Field(min_length=2, max_length=6)


class CitedPoint(Strict):
    text: str = Field(min_length=1, max_length=1600)
    source_ids: list[SourceId] = Field(min_length=1, max_length=6)

    @field_validator("source_ids")
    @classmethod
    def unique(cls, value: list[int]) -> list[int]:
        if len(value) != len(set(value)):
            raise ValueError("duplicate source ids")
        return value


class ReviewDraft(Strict):
    summary: str = Field(min_length=1, max_length=1000)
    findings: list[CitedPoint] = Field(min_length=1, max_length=6)
    recommendations: list[CitedPoint] = Field(min_length=1, max_length=6)
    limitations: str = Field(min_length=1, max_length=2000)


TOOL_ARGS: dict[str, type[Strict]] = {
    "list_content": NoArgs,
    "get_content": GetContentArgs,
    "compare_metrics": CompareArgs,
    "submit_draft": ReviewDraft,
}

TOOL_DESCRIPTIONS = {
    "list_content": "List the ids, titles and kinds of the items the user selected for this run.",
    "get_content": "Read one selected item: its script text and engagement snapshot. "
    "All selected items must be read before submitting.",
    "compare_metrics": "Compare absolute engagement counts of selected items against the first "
    "one: value, difference and ratio. There are no views, impressions or conversions.",
    "submit_draft": "Submit the review as a draft for human approval. Every finding and "
    "recommendation must cite the ids of items you have read.",
}


def tool_definitions() -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": TOOL_DESCRIPTIONS[name],
                "parameters": model.model_json_schema(),
            },
        }
        for name, model in TOOL_ARGS.items()
    ]
