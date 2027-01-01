from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from overbilling.pipeline import investigate, nodes, reviews
from overbilling.pipeline.nodes import Context, State, traced

Graph = CompiledStateGraph[State, Context, State, State]


def _after_ingest(state: State) -> str:
    return "match" if state["invoice"] else "decide"


def _after_calculate(state: State) -> str:
    # at most once, only for exceptions, and only when the supplier's records can be read
    if (
        nodes.clean(state)
        or state.get("investigation")
        or state.get("budget_exhausted")
        or not state.get("supplier_id")
    ):
        return "decide"
    return "investigate"


def _after_investigate(state: State) -> str:
    changed = state.get("corrected_order_id") or state.get("extra_clause_ids")
    return "match" if changed else "decide"


def _after_decide(state: State, runtime: Runtime[Context]) -> str:
    return END if runtime.context.check_only else "draft"


def build(checkpointer: BaseCheckpointSaver[Any]) -> Graph:
    graph = StateGraph(State, context_schema=Context)
    for name, node in [
        ("ingest", nodes.ingest),
        ("match", nodes.match),
        ("retrieve", nodes.retrieve),
        ("interpret", nodes.interpret),
        ("calculate", nodes.calculate),
        ("investigate", investigate.investigate),
        ("decide", nodes.decide_node),
        ("draft", nodes.draft),
    ]:
        graph.add_node(name, traced(name, node))
    graph.add_node("review", reviews.review)
    graph.add_node("finalise", reviews.finalise)

    graph.add_edge(START, "ingest")
    graph.add_conditional_edges("ingest", _after_ingest, ["match", "decide"])
    graph.add_edge("match", "retrieve")
    graph.add_edge("retrieve", "interpret")
    graph.add_edge("interpret", "calculate")
    graph.add_conditional_edges("calculate", _after_calculate, ["investigate", "decide"])
    graph.add_conditional_edges("investigate", _after_investigate, ["match", "decide"])
    graph.add_conditional_edges("decide", _after_decide, ["draft", END])
    graph.add_edge("draft", "review")
    graph.add_edge("review", "finalise")
    graph.add_edge("finalise", END)
    return graph.compile(checkpointer=checkpointer)
