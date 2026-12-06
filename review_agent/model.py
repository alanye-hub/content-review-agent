"""Model transport for the agent loop.

No automatic retries: a tool-calling request may already have been billed, so a
retry is an explicit user decision (see store.retry).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Protocol

import httpx

from review_agent.schemas import tool_definitions

MAX_OUTPUT_TOKENS = 1800
MAX_RESPONSE_BYTES = 256_000
MAX_CALLS_PER_TURN = 6


class ModelError(RuntimeError):
    pass


@dataclass
class AgentReply:
    calls: list[dict]
    reported_tokens: int


class ToolModel(Protocol):
    name: str

    async def complete(self, messages: list[dict], timeout: float) -> AgentReply: ...


def reservation_size(messages: list[dict]) -> int:
    """A deliberately conservative usage estimate reserved *before* each call:
    request bytes plus the maximum output plus framing. It is an application budget,
    not a bill."""
    body = json.dumps({"messages": messages, "tools": tool_definitions()}, ensure_ascii=False)
    return len(body.encode()) + MAX_OUTPUT_TOKENS + 2048


class OpenAICompatibleModel:
    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.base_url = (base_url or os.getenv("LLM_BASE_URL", "https://api.openai.com/v1")).rstrip(
            "/"
        )
        self.api_key = api_key or os.getenv("LLM_API_KEY", "")
        self.name = model or os.getenv("LLM_MODEL", "gpt-4o-mini")
        self.transport = transport
        if not self.api_key:
            raise ModelError("LLM_API_KEY is not set")

    async def complete(self, messages: list[dict], timeout: float) -> AgentReply:
        body = {
            "model": self.name,
            "messages": messages,
            "tools": tool_definitions(),
            "tool_choice": "required",
            "max_tokens": MAX_OUTPUT_TOKENS,
            "temperature": 0,
        }
        try:
            async with (
                httpx.AsyncClient(timeout=timeout, transport=self.transport) as client,
                client.stream(
                    "POST",
                    f"{self.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=body,
                ) as response,
            ):
                if response.status_code >= 400:
                    raise ModelError(f"model returned HTTP {response.status_code}")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_RESPONSE_BYTES:
                        raise ModelError("model response too large")
            payload = json.loads(data)
            message = payload["choices"][0]["message"]
            usage = payload.get("usage", {}).get("total_tokens", 0)
        except (httpx.HTTPError, TimeoutError) as exc:
            # Never echo transport errors: they can contain URLs or credentials.
            raise ModelError("model connection failed or timed out; not retried") from exc
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ModelError("unrecognized model response") from exc
        return AgentReply(
            normalize_calls(message.get("tool_calls")),
            usage if type(usage) is int and usage >= 0 else 0,
        )


def normalize_calls(calls: object) -> list[dict]:
    if not isinstance(calls, list) or not 1 <= len(calls) <= MAX_CALLS_PER_TURN:
        raise ModelError("model returned no usable tool calls")
    seen: set[str] = set()
    normalized = []
    for call in calls:
        try:
            call_id, name, arguments = (
                call["id"],
                call["function"]["name"],
                call["function"]["arguments"],
            )
        except (KeyError, TypeError) as exc:
            raise ModelError("malformed tool call") from exc
        if (
            not isinstance(call_id, str)
            or not 1 <= len(call_id) <= 100
            or call_id in seen
            or not isinstance(name, str)
            or len(name) > 80
            or not isinstance(arguments, str)
            or len(arguments) > 24_000
        ):
            raise ModelError("malformed tool call")
        seen.add(call_id)
        normalized.append(
            {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}
        )
    return normalized
