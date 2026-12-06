from __future__ import annotations

import json

from review_agent.tools import MAX_TEXT_CHARS, execute_tool, snapshot


def item(i: int, likes: int = 10, text: str = "Some script.") -> dict:
    return {
        "id": i,
        "title": f"Item {i}",
        "text": text,
        "metrics": {"likes": likes, "shares": 1, "comments": 1, "saves": 1},
    }


SOURCES = {s["id"]: s for s in (snapshot(item(1, 100)), snapshot(item(2, 300)))}


def draft(ids_a, ids_b) -> str:
    return json.dumps(
        {
            "summary": "s",
            "findings": [{"text": "f", "source_ids": ids_a}],
            "recommendations": [{"text": "r", "source_ids": ids_b}],
            "limitations": "l",
        }
    )


def test_unknown_tool_is_refused():
    assert "error" in execute_tool("run_sql", "{}", SOURCES, set())


def test_invalid_arguments_are_refused_not_raised():
    assert "error" in execute_tool("get_content", '{"source_id": "1"}', SOURCES, set())
    assert "error" in execute_tool("get_content", '{"source_id": 1, "x": 2}', SOURCES, set())
    assert "error" in execute_tool("get_content", "not json", SOURCES, set())


def test_reading_outside_the_selection_is_refused():
    read: set[int] = set()
    result = execute_tool("get_content", '{"source_id": 99}', SOURCES, read)
    assert "error" in result and read == set()


def test_compare_rejects_duplicates_and_foreign_ids():
    assert "error" in execute_tool("compare_metrics", '{"source_ids": [1, 1]}', SOURCES, set())
    assert "error" in execute_tool("compare_metrics", '{"source_ids": [1, 7]}', SOURCES, set())
    ok = execute_tool("compare_metrics", '{"source_ids": [1, 2]}', SOURCES, set())
    assert ok["items"][1]["metrics"]["likes"] == {"value": 300, "delta": 200, "ratio": 3.0}


def test_submit_requires_reading_everything_first():
    assert "error" in execute_tool("submit_draft", draft([1], [2]), SOURCES, {1})


def test_submit_requires_citing_two_read_sources():
    assert "error" in execute_tool("submit_draft", draft([1], [1]), SOURCES, {1, 2})
    assert "draft" in execute_tool("submit_draft", draft([1], [2]), SOURCES, {1, 2})


def test_long_text_is_truncated_and_flagged():
    snap = snapshot(item(1, text="x" * (MAX_TEXT_CHARS + 10)))
    assert len(snap["text"]) == MAX_TEXT_CHARS
    assert snap["text_truncated"] is True
