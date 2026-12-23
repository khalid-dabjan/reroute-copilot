"""The graph: load, interpret_notes, assess, allocate, review_cases, verify, compose_plan,
human_review, then apply_decisions, which loops back until every booking is decided."""

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send

from app.agent.decisions import pending
from app.agent.nodes import AgentNodes, Deps, Work, to_review, traced
from app.agent.state import AgentState, CaseInput


def _case_input(state: AgentState, locator: str, attempt: int) -> CaseInput:
    previous = state.get("reviews", {}).get(locator, {}) if attempt > 1 else {}
    return CaseInput(
        run_id=state["run_id"],
        on_date=state["cancelled"]["departure_date"],
        locator=locator,
        case=state["cases"][locator],
        attempt=attempt,
        problems=state["retry"].get(locator, []),
        sections=previous.get("sections", []),
    )


def _after_allocate(state: AgentState) -> list[Send] | str:
    """One parallel task per booking to explain. A finished task is checkpointed on its own,
    so a crash does not pay for it again."""
    cases = [Send("review_case", _case_input(state, loc, 1)) for loc in to_review(state)]
    return cases or "compose_plan"


def _after_verify(state: AgentState) -> list[Send] | str:
    retries = [Send("review_case", _case_input(state, loc, 2)) for loc in state["retry"]]
    return retries or "compose_plan"


def _after_compose(state: AgentState) -> str:
    return "human_review" if pending(state) else END


def _after_decisions(state: AgentState) -> str:
    if any(d["action"] == "edit" for d in state["submission"]["decisions"]):
        return "allocate"
    return "human_review" if pending(state) else END


def build_graph(
    deps: Deps, checkpointer: BaseCheckpointSaver[Any]
) -> CompiledStateGraph[AgentState, None, AgentState, AgentState]:
    nodes = AgentNodes(deps)
    graph = StateGraph(AgentState)
    for name in (
        "load",
        "interpret_notes",
        "assess",
        "allocate",
        "verify",
        "compose_plan",
        "apply_decisions",
    ):
        work: Work[AgentState] = getattr(nodes, name)
        graph.add_node(name, traced(deps.tracer, name, work), input_schema=AgentState)
    review = traced(deps.tracer, "review_case", nodes.review_case)
    graph.add_node("review_case", review, input_schema=CaseInput)
    graph.add_node("human_review", nodes.human_review)

    graph.add_edge(START, "load")
    graph.add_edge("load", "interpret_notes")
    graph.add_edge("interpret_notes", "assess")
    graph.add_edge("assess", "allocate")
    graph.add_conditional_edges("allocate", _after_allocate, ["review_case", "compose_plan"])
    graph.add_edge("review_case", "verify")
    graph.add_conditional_edges("verify", _after_verify, ["review_case", "compose_plan"])
    graph.add_conditional_edges("compose_plan", _after_compose, ["human_review", END])
    graph.add_edge("human_review", "apply_decisions")
    graph.add_conditional_edges(
        "apply_decisions", _after_decisions, ["allocate", "human_review", END]
    )
    return graph.compile(checkpointer=checkpointer)
