"""LangGraph StateGraph compose — Sprint 3 + checkpointer in Sprint 6.

Topology (per plan.md §2.1):

    START
      │
      ▼
    preprocess ──[needs_clarification?]──► refusal_clarify ──► END
      │
      ▼ (else)
    retrieve ──[0 chunks?]──► refusal_no_data ──► END
      │
      ▼ (else)
    generate ──► validate ──► END
                  (validate can flag refused=True/reason=grounded)

Sprint 6: `compile_graph(checkpointer)` accepts an AsyncPostgresSaver
so the graph persists state per `thread_id` (= agent_sessions.id). The
unparameterised `get_compiled_graph()` stays for tests and curl that
don't care about multi-turn memory.
"""

from __future__ import annotations

import logging
from functools import lru_cache

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from vetdoc_agent.graph.edges import (
    after_preprocess,
    after_retrieve,
    refusal_clarify_node,
    refusal_no_data_node,
)
from vetdoc_agent.graph.nodes.generate import generate_node
from vetdoc_agent.graph.nodes.graph_retrieve import graph_retrieve_node
from vetdoc_agent.graph.nodes.hybrid_merge import hybrid_merge_node
from vetdoc_agent.graph.nodes.preprocess import preprocess_node
from vetdoc_agent.graph.nodes.retrieve import retrieve_node
from vetdoc_agent.graph.nodes.validate import validate_node
from vetdoc_agent.graph.state import AgentState

logger = logging.getLogger(__name__)


def build_graph() -> StateGraph:
    """Construct an UNCOMPILED StateGraph. Tests use this to swap nodes."""
    graph = StateGraph(AgentState)

    graph.add_node("preprocess", preprocess_node)
    graph.add_node("retrieve", retrieve_node)
    graph.add_node("graph_retrieve", graph_retrieve_node)
    graph.add_node("hybrid_merge", hybrid_merge_node)
    graph.add_node("generate", generate_node)
    graph.add_node("validate", validate_node)
    graph.add_node("refusal_clarify", refusal_clarify_node)
    graph.add_node("refusal_no_data", refusal_no_data_node)

    graph.add_edge(START, "preprocess")

    graph.add_conditional_edges(
        "preprocess",
        after_preprocess,
        {
            "retrieve": "retrieve",
            "graph_retrieve": "graph_retrieve",
            "hybrid_merge": "hybrid_merge",
            "refusal_clarify": "refusal_clarify",
        },
    )
    # All three retrieval paths use the same post-retrieve refusal check
    # ("0 chunks?" → refusal_no_data, else → generate).
    graph.add_conditional_edges(
        "retrieve",
        after_retrieve,
        {
            "generate": "generate",
            "refusal_no_data": "refusal_no_data",
        },
    )
    graph.add_conditional_edges(
        "graph_retrieve",
        after_retrieve,
        {
            "generate": "generate",
            "refusal_no_data": "refusal_no_data",
        },
    )
    graph.add_conditional_edges(
        "hybrid_merge",
        after_retrieve,
        {
            "generate": "generate",
            "refusal_no_data": "refusal_no_data",
        },
    )

    graph.add_edge("generate", "validate")

    graph.add_edge("validate", END)
    graph.add_edge("refusal_clarify", END)
    graph.add_edge("refusal_no_data", END)

    return graph


def compile_graph(checkpointer: BaseCheckpointSaver | None = None):
    """Compile the graph with an optional checkpointer (Sprint 6).

    When a checkpointer is given, callers MUST pass
    `config={"configurable": {"thread_id": session_id}}` to ainvoke /
    astream / aget_state. Without that key the graph behaves as
    stateless (LangGraph error otherwise).
    """
    graph = build_graph()
    compiled = graph.compile(checkpointer=checkpointer)
    logger.info(
        "LangGraph compiled (checkpointer=%s)",
        type(checkpointer).__name__ if checkpointer else "none",
    )
    return compiled


@lru_cache(maxsize=1)
def get_compiled_graph():
    """Stateless singleton for tests / unit smoke / curl."""
    return compile_graph(checkpointer=None)
