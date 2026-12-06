from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from review_agent.model import ModelError, OpenAICompatibleModel
from review_agent.runner import execute_run
from review_agent.schemas import RunLimits
from review_agent.scripted import SCRIPTED, SlowModel
from review_agent.store import Store, StoreError

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


def items() -> list[dict]:
    return [
        {
            "id": i,
            "title": f"Item {i}",
            "text": f"Script number {i}.",
            "metrics": {"likes": 100 * i, "shares": i, "comments": i, "saves": i},
        }
        for i in (1, 2)
    ]


@pytest.fixture
def store(tmp_path) -> Store:
    return Store(tmp_path / "runs.db")


async def start(store: Store, model, limits: RunLimits | None = None, key="request-0001"):
    run_id = store.create_run(key, "Compare these two scripts.", items(), limits)
    token = store.claim(run_id)
    await execute_run(store, model, run_id, token)
    return store.get(run_id)


async def test_good_run_ends_awaiting_review_with_a_full_trace(store):
    run = await start(store, SCRIPTED["good"]())
    assert run["status"] == "awaiting_review"
    assert run["draft"] and run["draft_hash"]
    names = [s["name"] for s in run["steps"] if s["kind"] == "tool"]
    assert names == [
        "list_content",
        "get_content",
        "get_content",
        "compare_metrics",
        "submit_draft",
    ]
    assert run["reserved_tokens"] > 0


async def test_model_corrects_itself_after_a_tool_error(store):
    run = await start(store, SCRIPTED["skips-reading"]())
    assert run["status"] == "awaiting_review"
    first_tool = next(s for s in run["steps"] if s["kind"] == "tool")
    assert "error" in first_tool["payload"]["result"]


async def test_step_limit_stops_a_looping_model(store):
    run = await start(store, SCRIPTED["stubborn"](), RunLimits(max_steps=3))
    assert run["status"] == "failed"
    assert "step limit" in run["error"]
    assert sum(s["kind"] == "model" for s in run["steps"]) == 3


async def test_budget_is_checked_before_each_model_call(store):
    run = await start(store, SCRIPTED["good"](), RunLimits(token_budget=5_000))
    assert run["status"] == "failed"
    assert "budget" in run["error"]
    assert run["steps"] == []  # no model call was made


async def test_deadline_interrupts_a_slow_model(store):
    run = await start(store, SlowModel(delay=5), RunLimits(timeout_seconds=1))
    assert run["status"] == "interrupted"


async def test_cancel_stops_the_run_mid_call(store):
    run_id = store.create_run("request-cancel", "Compare.", items())
    token = store.claim(run_id)
    task = asyncio.create_task(execute_run(store, SlowModel(delay=5), run_id, token))
    await asyncio.sleep(0.3)
    assert store.cancel(run_id)
    await asyncio.wait_for(task, timeout=3)
    run = store.get(run_id)
    assert run["status"] == "cancelled"
    assert run["draft"] is None


async def test_stale_worker_cannot_write_after_retry(store):
    run_id = store.create_run("request-stale", "Compare.", items())
    old_token = store.claim(run_id)
    store.cancel(run_id)
    store.retry(run_id, expected_attempt=1)
    new_token = store.claim(run_id)
    await execute_run(store, SCRIPTED["good"](), run_id, old_token)  # stale worker
    assert store.get(run_id)["status"] == "running"  # untouched
    await execute_run(store, SCRIPTED["good"](), run_id, new_token)
    run = store.get(run_id)
    assert run["status"] == "awaiting_review" and run["attempt"] == 2


async def test_retry_reuses_the_snapshot_and_keeps_usage(store):
    # The good model needs 4 turns; limits belong to the run and carry over to retries.
    run = await start(store, SCRIPTED["stubborn"](), RunLimits(max_steps=4))
    used = run["reserved_tokens"]
    store.retry(run["id"], expected_attempt=1)
    with pytest.raises(StoreError):
        store.retry(run["id"], expected_attempt=1)  # double click
    token = store.claim(run["id"])
    await execute_run(store, SCRIPTED["good"](), run["id"], token)
    again = store.get(run["id"])
    assert again["status"] == "awaiting_review"
    assert again["sources"] == run["sources"]
    assert again["reserved_tokens"] > used


async def test_approval_saves_the_reviewed_draft_once(store):
    run = await start(store, SCRIPTED["good"]())
    with pytest.raises(StoreError):
        store.approve(run["id"], "0" * 64)  # not the draft the reviewer saw
    first = store.approve(run["id"], run["draft_hash"])
    assert store.approve(run["id"], run["draft_hash"]) == first
    assert store.get(run["id"])["status"] == "approved"


def test_create_run_is_idempotent_per_request_key(store):
    a = store.create_run("request-same", "Compare.", items())
    assert store.create_run("request-same", "Compare.", items()) == a
    with pytest.raises(StoreError):
        store.create_run("request-same", "Something else.", items())


async def test_openai_client_normalizes_tool_calls():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["tool_choice"] == "required"
        call = {
            "id": "c1",
            "type": "function",
            "function": {"name": "list_content", "arguments": "{}"},
        }  # noqa: E501
        return httpx.Response(
            200,
            json={"choices": [{"message": {"tool_calls": [call]}}], "usage": {"total_tokens": 42}},
        )

    model = OpenAICompatibleModel("https://x.invalid/v1", "k", "m", httpx.MockTransport(handler))
    reply = await model.complete([{"role": "user", "content": "hi"}], timeout=5)
    assert reply.reported_tokens == 42
    assert reply.calls[0]["function"]["name"] == "list_content"


async def test_openai_client_refuses_replies_without_tool_calls():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "hello"}}]})

    model = OpenAICompatibleModel("https://x.invalid/v1", "k", "m", httpx.MockTransport(handler))
    with pytest.raises(ModelError):
        await model.complete([], timeout=5)
