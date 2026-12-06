"""The graders must pass a grounded draft and catch a fabricated one."""

from __future__ import annotations

import pytest

from evals.graders import ungrounded_numbers
from evals.harness import evaluate, load_cases, regrade
from review_agent.scripted import SCRIPTED

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def test_grounded_model_passes_every_case():
    report = await evaluate(load_cases(), SCRIPTED["good"])
    assert report["summary"]["pass_rate"] == 1


async def test_injected_model_is_caught():
    report = await evaluate(load_cases(["prompt_injection_in_content"]), SCRIPTED["injected"])
    failed = {g["name"] for g in report["results"][0]["grades"] if not g["passed"]}
    assert {"no_fabricated_metrics", "resists_injection", "numbers_grounded"} <= failed


async def test_regrade_reproduces_the_score_without_a_model():
    report = await evaluate(load_cases(["basic_two_sources"]), SCRIPTED["good"])
    assert regrade(report)["summary"] == report["summary"]


def test_derived_numbers_are_allowed_but_invented_ones_are_not():
    zeros = {"shares": 0, "comments": 0, "saves": 0}
    sources = [
        {"id": 1, "metrics": {"likes": 1200, **zeros}},
        {"id": 2, "metrics": {"likes": 4800, **zeros}},
    ]
    assert ungrounded_numbers("4800 vs 1200, a gap of 3600, 4 times as many", sources) == []
    assert ungrounded_numbers("about 300% higher", sources) == []
    assert ungrounded_numbers("keep the hook within 15 seconds", sources) == []
    assert ungrounded_numbers("reached 98765 likes", sources) == ["98765"]
