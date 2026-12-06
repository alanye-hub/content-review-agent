"""Tool execution. Pure functions over an immutable, user-authorized snapshot.

The model can ask for anything; this module decides what it actually gets. Errors
are returned to the model as data so it can correct itself, never raised.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from review_agent.schemas import METRICS, TOOL_ARGS, ReviewDraft

MAX_TEXT_CHARS = 6000


def snapshot(item: dict[str, Any]) -> dict[str, Any]:
    """Freeze what the agent may see. Long text is truncated and the truncation is
    recorded, so the draft can disclose it."""
    text = item["text"]
    return {
        "id": item["id"],
        "title": item["title"],
        "kind": item.get("kind", "video"),
        "benchmark_for": item.get("benchmark_for"),
        "text": text[:MAX_TEXT_CHARS],
        "text_truncated": len(text) > MAX_TEXT_CHARS,
        "metrics": {name: int(item["metrics"][name]) for name in METRICS},
        "note": "Engagement counts only. No views, impressions, watch time or conversions.",
    }


def execute_tool(
    name: str, arguments: str, sources: dict[int, dict[str, Any]], read_ids: set[int]
) -> dict[str, Any]:
    model = TOOL_ARGS.get(name)
    if model is None:
        return {"error": "Unknown tool. Use only the tools provided."}
    try:
        args = model.model_validate_json(arguments)
    except (ValidationError, ValueError):
        return {"error": "Arguments do not match the tool schema. Check fields and types."}

    if name == "list_content":
        return {
            "items": [
                {"id": s["id"], "title": s["title"], "kind": s["kind"]} for s in sources.values()
            ]
        }

    if name == "get_content":
        if args.source_id not in sources:
            return {"error": "That id is outside the items selected for this run."}
        read_ids.add(args.source_id)
        return {"source": sources[args.source_id]}

    if name == "compare_metrics":
        ids = args.source_ids
        if len(set(ids)) != len(ids) or not set(ids) <= set(sources):
            return {"error": "Duplicate ids, or ids outside the items selected for this run."}
        base = sources[ids[0]]["metrics"]
        return {
            "baseline_id": ids[0],
            "items": [
                {
                    "source_id": sid,
                    "metrics": {
                        key: {
                            "value": sources[sid]["metrics"][key],
                            "delta": sources[sid]["metrics"][key] - base[key],
                            "ratio": round(sources[sid]["metrics"][key] / base[key], 4)
                            if base[key]
                            else None,
                        }
                        for key in METRICS
                    },
                }
                for sid in ids
            ],
            "limits": "Absolute counts only, not rates. No views or impressions: "
            "do not infer conversion or causation.",
        }

    assert isinstance(args, ReviewDraft)
    if read_ids != set(sources):
        return {"error": "Read every selected item with get_content before submitting."}
    cited = {i for point in [*args.findings, *args.recommendations] for i in point.source_ids}
    if not cited <= read_ids or len(cited) < 2:
        return {"error": "Cite only items you have read, and at least two different items."}
    return {"draft": args.model_dump()}
