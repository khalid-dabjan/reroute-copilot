"""Every model call goes through here: budget, validation with one repair, tools, recording."""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import LLMCall, Run
from app.db.trace import Event, append_event
from app.llm.budget import RunBudget
from app.llm.prices import price_for
from app.llm.transport import (
    Effort,
    LLMReply,
    LLMRequest,
    LLMTimeoutError,
    LLMTransport,
    LLMUnavailableError,
    ToolCall,
    Usage,
)

logger = logging.getLogger(__name__)

# Deliberately low, so the estimate before sending is higher than the real token count.
_CHARS_PER_TOKEN = 2


class LLMOutputError(RuntimeError):
    """No usable answer after the allowed attempts. The case goes to manual handling."""


@dataclass(frozen=True)
class ToolOutcome:
    content: str
    is_error: bool = False


ToolExecutor = Callable[[ToolCall], Awaitable[ToolOutcome]]


@dataclass(frozen=True)
class Task[T: BaseModel]:
    run_id: uuid.UUID
    node: str
    subject: str | None
    model: str
    system: str
    prompt: str
    output: type[T]
    max_tokens: int
    effort: Effort = "low"
    tools: list[dict[str, Any]] = field(default_factory=list)
    max_steps: int = 2  # requests in total, repairs included


def _repair_message(error: ValidationError) -> dict[str, Any]:
    problems = [f"{'.'.join(map(str, e['loc'])) or 'answer'}: {e['msg']}" for e in error.errors()]
    return {
        "role": "user",
        "content": "Your answer did not match the required format:\n"
        + "\n".join(problems)
        + "\nAnswer again with every problem fixed.",
    }


class LLMClient:
    def __init__(
        self,
        transport: LLMTransport,
        sessionmaker: async_sessionmaker[AsyncSession],
        default_budget: Decimal,
    ) -> None:
        self._transport = transport
        self._sessionmaker = sessionmaker
        self._default_budget = default_budget
        self._budgets: dict[uuid.UUID, RunBudget] = {}
        self._loading = asyncio.Lock()

    async def _budget(self, run_id: uuid.UUID) -> RunBudget:
        async with self._loading:
            if run_id not in self._budgets:
                async with self._sessionmaker() as session:
                    limit = await session.scalar(select(Run.budget_usd).where(Run.id == run_id))
                    spent = await session.scalar(
                        select(func.sum(LLMCall.cost_usd)).where(LLMCall.run_id == run_id)
                    )
                self._budgets[run_id] = RunBudget(
                    limit=self._default_budget if limit is None else limit,
                    spent=spent or Decimal(0),
                )
            return self._budgets[run_id]

    def forget(self, run_id: uuid.UUID) -> None:
        """Drop the cached budget when a run pauses. It is rebuilt from the database."""
        self._budgets.pop(run_id, None)

    async def _record(
        self,
        request: LLMRequest,
        run_id: uuid.UUID,
        outcome: str,
        usage: Usage,
        cost: Decimal,
        latency_ms: int,
    ) -> None:
        tokens = {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_tokens": usage.cache_read_tokens,
            "cache_write_tokens": usage.cache_write_tokens,
        }
        async with self._sessionmaker() as session, session.begin():
            session.add(
                LLMCall(
                    run_id=run_id,
                    node=request.node,
                    subject=request.subject,
                    model=request.model,
                    outcome=outcome,
                    cost_usd=cost,
                    latency_ms=latency_ms,
                    **tokens,
                )
            )
            await append_event(
                session,
                run_id,
                Event(
                    kind="llm",
                    name=request.node,
                    status=outcome,
                    subject=request.subject,
                    summary=f"{request.model}: {outcome.replace('_', ' ')}",
                    data={"model": request.model, "cost_usd": str(cost), **tokens},
                    duration_ms=latency_ms,
                ),
            )
        logger.info(
            "llm call",
            extra={
                "run_id": str(run_id),
                "node": request.node,
                "subject": request.subject,
                "outcome": outcome,
                "cost_usd": str(cost),
            },
        )

    async def _send[T: BaseModel](
        self, task: Task[T], messages: list[dict[str, Any]], *, allow_tools: bool
    ) -> tuple[LLMReply, T | ValidationError | None]:
        """One request. Returns the reply and, when it is a final answer, the parsed output
        or its validation error."""
        price = price_for(task.model)
        request = LLMRequest(
            node=task.node,
            subject=task.subject,
            model=task.model,
            system=task.system,
            messages=list(messages),
            output=task.output,
            max_tokens=task.max_tokens,
            effort=task.effort,
            tools=task.tools,
            allow_tools=allow_tools,
        )
        size = len(json.dumps([task.system, messages, task.tools], default=str)) + len(
            json.dumps(task.output.model_json_schema())
        )
        worst = price.worst_case(size // _CHARS_PER_TOKEN, task.max_tokens)
        budget = await self._budget(task.run_id)
        await budget.reserve(worst)

        actual = worst  # kept if the call is cancelled or times out: it may have been billed
        started = time.monotonic()
        outcome, usage = "cancelled", Usage()
        try:
            reply = await self._transport.send(request)
            usage, actual = reply.usage, price.cost(reply.usage)
            parsed: T | ValidationError | None = None
            outcome = reply.stop_reason
            if reply.stop_reason == "end_turn":
                try:
                    parsed, outcome = task.output.model_validate_json(reply.text), "ok"
                except ValidationError as error:
                    parsed, outcome = error, "invalid_output"
            return reply, parsed
        except LLMTimeoutError:
            outcome = "timeout"
            raise
        except Exception as error:
            outcome, actual = type(error).__name__, Decimal(0)
            raise
        finally:
            await budget.settle(reserved=worst, actual=actual)
            latency_ms = int((time.monotonic() - started) * 1000)
            await self._record(request, task.run_id, outcome[:24], usage, actual, latency_ms)

    async def complete[T: BaseModel](self, task: Task[T], execute: ToolExecutor | None = None) -> T:
        """Ask until there is a valid answer, running tools in between, within max_steps.

        Raises LLMOutputError, or BudgetExceededError before a request that may not fit.
        """
        messages: list[dict[str, Any]] = [{"role": "user", "content": task.prompt}]
        second_chance = True
        for step in range(1, task.max_steps + 1):
            try:
                reply, parsed = await self._send(task, messages, allow_tools=step < task.max_steps)
            except (LLMTimeoutError, LLMUnavailableError) as error:
                raise LLMOutputError(f"model unavailable: {error}") from error
            if isinstance(parsed, BaseModel):
                return parsed
            if reply.stop_reason == "tool_use" and execute is not None and step < task.max_steps:
                results = await asyncio.gather(*(execute(call) for call in reply.tool_calls))
                messages += [
                    {"role": "assistant", "content": reply.content},
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": call.id,
                                "content": result.content,
                                "is_error": result.is_error,
                            }
                            for call, result in zip(reply.tool_calls, results, strict=True)
                        ],
                    },
                ]
                continue
            if reply.stop_reason == "refusal" or not second_chance:
                raise LLMOutputError(f"no usable answer: {reply.stop_reason}")
            second_chance = False
            if isinstance(parsed, ValidationError):
                messages += [
                    {"role": "assistant", "content": reply.content},
                    _repair_message(parsed),
                ]
            # Otherwise the answer was cut off or broke the schema: ask again unchanged.
        raise LLMOutputError(f"no answer within {task.max_steps} steps")
