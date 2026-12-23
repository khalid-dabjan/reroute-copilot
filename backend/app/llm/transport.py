"""One request to the model and its reply. The Anthropic SDK is used only in this file."""

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import anthropic
from anthropic import AsyncAnthropic
from pydantic import BaseModel

Effort = Literal["low", "medium", "high"]


class LLMConfigError(RuntimeError):
    """Wrong key, model or request. Every call would fail, so the run stops."""


class LLMTimeoutError(RuntimeError):
    """No reply in time, after the SDK's own retries. It may still have been billed."""


class LLMUnavailableError(RuntimeError):
    """Rate limited, overloaded or unreachable, after the SDK's own retries."""


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class LLMRequest:
    node: str
    subject: str | None
    model: str
    system: str
    messages: list[dict[str, Any]]
    output: type[BaseModel]
    max_tokens: int
    effort: Effort
    tools: list[dict[str, Any]] = field(default_factory=list)
    allow_tools: bool = True


@dataclass(frozen=True)
class LLMReply:
    content: list[dict[str, Any]]  # sent back unchanged when the conversation continues
    stop_reason: str
    text: str
    tool_calls: list[ToolCall]
    usage: Usage


class LLMTransport(Protocol):
    async def send(self, request: LLMRequest) -> LLMReply: ...


class AnthropicTransport:
    """The SDK retries timeouts, rate limits and server errors itself, with backoff."""

    def __init__(self, api_key: str, *, timeout_seconds: float, max_retries: int) -> None:
        self._client = AsyncAnthropic(
            api_key=api_key, timeout=timeout_seconds, max_retries=max_retries
        )

    async def close(self) -> None:
        await self._client.close()

    async def send(self, request: LLMRequest) -> LLMReply:
        options: dict[str, Any] = {
            "messages": request.messages,
            "output_config": {
                "effort": request.effort,
                "format": {
                    "type": "json_schema",
                    "schema": anthropic.transform_schema(request.output),
                },
            },
        }
        if request.tools:
            options["tools"] = request.tools
            options["tool_choice"] = {"type": "auto" if request.allow_tools else "none"}
            # Only the tool loop resends a growing conversation, so only it gains from caching.
            options["cache_control"] = {"type": "ephemeral"}
        try:
            message = await self._client.messages.create(
                model=request.model,
                max_tokens=request.max_tokens,
                system=request.system,
                **options,
            )
        except anthropic.APITimeoutError as error:
            raise LLMTimeoutError("the model did not answer in time") from error
        except (anthropic.APIConnectionError, anthropic.RateLimitError) as error:
            raise LLMUnavailableError(type(error).__name__) from error
        except anthropic.APIStatusError as error:
            if error.status_code >= 500:
                raise LLMUnavailableError(f"HTTP {error.status_code}") from error
            raise LLMConfigError(f"HTTP {error.status_code}: {error.message}") from error
        texts = [b.text for b in message.content if b.type == "text"]
        usage = message.usage
        return LLMReply(
            content=[b.to_dict() for b in message.content],
            stop_reason=message.stop_reason or "unknown",
            text=texts[-1] if texts else "",
            tool_calls=[
                ToolCall(id=b.id, name=b.name, input=dict(b.input))
                for b in message.content
                if b.type == "tool_use"
            ],
            usage=Usage(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_tokens=usage.cache_read_input_tokens or 0,
                cache_write_tokens=usage.cache_creation_input_tokens or 0,
            ),
        )
