"""The LLM wrapper: validation, one repair, tools, cost recording and the budget."""

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import LLMCall, Run, TraceEvent
from app.llm.budget import BudgetExceededError, RunBudget
from app.llm.client import LLMClient, LLMOutputError, Task, ToolOutcome
from app.llm.transport import LLMReply, LLMRequest, LLMTimeoutError, ToolCall, Usage

pytestmark = pytest.mark.anyio

SM = async_sessionmaker[AsyncSession]
MODEL = "claude-haiku-5-5"


class Answer(BaseModel):
    flight: str


class Scripted:
    """Returns the given replies in order and keeps every request."""

    def __init__(self, *replies: LLMReply | Exception) -> None:
        self.replies = list(replies)
        self.requests: list[LLMRequest] = []

    async def send(self, request: LLMRequest) -> LLMReply:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def text(value: str, stop: str = "end_turn") -> LLMReply:
    return LLMReply(
        content=[{"type": "text", "text": value}],
        stop_reason=stop,
        text=value,
        tool_calls=[],
        usage=Usage(input_tokens=1000, output_tokens=100),
    )


def tool_use(name: str = "lookup") -> LLMReply:
    call = ToolCall(id="t1", name=name, input={"q": "x"})
    return LLMReply(
        content=[{"type": "tool_use", "id": "t1", "name": name, "input": {"q": "x"}}],
        stop_reason="tool_use",
        text="",
        tool_calls=[call],
        usage=Usage(input_tokens=1000, output_tokens=100),
    )


def task(run_id: uuid.UUID, **changes: Any) -> Task[Answer]:
    base: dict[str, Any] = {
        "run_id": run_id,
        "node": "review_case",
        "subject": "ABC123",
        "model": MODEL,
        "system": "sys",
        "prompt": "hello",
        "output": Answer,
        "max_tokens": 1000,
    }
    return Task[Answer](**{**base, **changes})


async def _calls(sessionmaker: SM, run_id: uuid.UUID) -> list[LLMCall]:
    async with sessionmaker() as session:
        rows = await session.scalars(
            select(LLMCall).where(LLMCall.run_id == run_id).order_by(LLMCall.created_at)
        )
        return list(rows)


async def test_valid_answer_is_parsed_and_recorded(sessionmaker: SM, run_id: uuid.UUID) -> None:
    client = LLMClient(Scripted(text('{"flight": "FCR103"}')), sessionmaker, Decimal(1))
    assert (await client.complete(task(run_id))).flight == "FCR103"

    (call,) = await _calls(sessionmaker, run_id)
    assert (call.outcome, call.input_tokens, call.output_tokens) == ("ok", 1000, 100)
    # 1000 x $0.10 and 100 x $0.50 per million tokens
    assert call.cost_usd == Decimal("0.000150")
    async with sessionmaker() as session:
        event = await session.scalar(select(TraceEvent).where(TraceEvent.run_id == run_id))
    assert event is not None and event.kind == "llm" and event.subject == "ABC123"


async def test_invalid_answer_gets_one_repair_with_the_error(
    sessionmaker: SM, run_id: uuid.UUID
) -> None:
    transport = Scripted(text('{"wrong": 1}'), text('{"flight": "FCR105"}'))
    client = LLMClient(transport, sessionmaker, Decimal(1))
    assert (await client.complete(task(run_id))).flight == "FCR105"
    repair = transport.requests[1].messages
    assert [m["role"] for m in repair] == ["user", "assistant", "user"]
    assert "flight" in str(repair[-1]["content"]) and "Field required" in str(repair[-1])


async def test_two_invalid_answers_fail(sessionmaker: SM, run_id: uuid.UUID) -> None:
    client = LLMClient(Scripted(text("{}"), text("{}")), sessionmaker, Decimal(1))
    with pytest.raises(LLMOutputError):
        await client.complete(task(run_id))
    assert [c.outcome for c in await _calls(sessionmaker, run_id)] == ["invalid_output"] * 2


async def test_refusal_fails_at_once(sessionmaker: SM, run_id: uuid.UUID) -> None:
    transport = Scripted(text("", stop="refusal"))
    with pytest.raises(LLMOutputError, match="refusal"):
        await LLMClient(transport, sessionmaker, Decimal(1)).complete(task(run_id))
    assert len(transport.requests) == 1


async def test_cut_off_answer_is_never_parsed(sessionmaker: SM, run_id: uuid.UUID) -> None:
    transport = Scripted(text('{"flight": "FCR1"}', stop="max_tokens"), text('{"flight": "OK"}'))
    result = await LLMClient(transport, sessionmaker, Decimal(1)).complete(task(run_id))
    assert result.flight == "OK"
    assert transport.requests[0].messages == transport.requests[1].messages


async def test_tool_loop_runs_tools_and_stops_at_the_limit(
    sessionmaker: SM, run_id: uuid.UUID
) -> None:
    seen: list[ToolCall] = []

    async def execute(call: ToolCall) -> ToolOutcome:
        seen.append(call)
        return ToolOutcome("found it")

    transport = Scripted(tool_use(), tool_use(), text('{"flight": "FCR103"}'))
    client = LLMClient(transport, sessionmaker, Decimal(1))
    tools = [{"name": "lookup", "input_schema": {"type": "object"}}]
    result = await client.complete(task(run_id, tools=tools, max_steps=3), execute)
    assert result.flight == "FCR103"
    assert len(seen) == 2
    assert [r.allow_tools for r in transport.requests] == [True, True, False]
    assert transport.requests[1].messages[-1]["content"][0]["tool_use_id"] == "t1"


async def test_no_answer_within_the_step_limit_fails(sessionmaker: SM, run_id: uuid.UUID) -> None:
    async def execute(call: ToolCall) -> ToolOutcome:
        return ToolOutcome("again")

    transport = Scripted(tool_use(), tool_use())
    client = LLMClient(transport, sessionmaker, Decimal(1))
    with pytest.raises(LLMOutputError):
        await client.complete(task(run_id, tools=[{"name": "lookup"}], max_steps=2), execute)


async def test_budget_refuses_before_sending(sessionmaker: SM, run_id: uuid.UUID) -> None:
    transport = Scripted(text('{"flight": "FCR103"}'))
    client = LLMClient(transport, sessionmaker, Decimal("0.0001"))
    with pytest.raises(BudgetExceededError):
        await client.complete(task(run_id))
    assert transport.requests == []


async def test_budget_counts_what_the_run_already_spent(
    sessionmaker: SM, run_id: uuid.UUID
) -> None:
    async with sessionmaker() as session, session.begin():
        await session.execute(
            update(Run).where(Run.id == run_id).values(budget_usd=Decimal("0.0015"))
        )
    first = LLMClient(Scripted(text('{"flight": "A"}')), sessionmaker, Decimal(1))
    await first.complete(task(run_id, max_tokens=2000))
    # A new client, as after a restart: $0.00015 is spent, so the same call still fits, but
    # one that could cost $0.0014 or more does not.
    second = LLMClient(Scripted(text('{"flight": "A"}')), sessionmaker, Decimal(1))
    with pytest.raises(BudgetExceededError):
        await second.complete(task(run_id, max_tokens=2800))


async def test_a_timeout_counts_as_the_worst_case_cost(sessionmaker: SM, run_id: uuid.UUID) -> None:
    client = LLMClient(Scripted(LLMTimeoutError("slow")), sessionmaker, Decimal(1))
    with pytest.raises(LLMOutputError):
        await client.complete(task(run_id))
    (call,) = await _calls(sessionmaker, run_id)
    assert call.outcome == "timeout"
    assert call.cost_usd >= Decimal("0.0005")  # 1000 output tokens at $0.50 per million


async def test_reservations_wait_for_running_calls_before_giving_up() -> None:
    budget = RunBudget(limit=Decimal(10), spent=Decimal(0))
    await budget.reserve(Decimal(8))
    waiting = asyncio.create_task(budget.reserve(Decimal(5)))
    await asyncio.sleep(0)
    assert not waiting.done()
    await budget.settle(reserved=Decimal(8), actual=Decimal(1))
    await waiting
    with pytest.raises(BudgetExceededError):
        await budget.reserve(Decimal(10))
    with pytest.raises(BudgetExceededError):  # stopped for good, even for a small call
        await budget.reserve(Decimal("0.01"))
