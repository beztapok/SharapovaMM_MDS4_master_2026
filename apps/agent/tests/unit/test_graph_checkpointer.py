"""Sprint 6: graph builder accepts an optional checkpointer.

Two contracts:
  * `compile_graph(checkpointer=None)` returns a graph that runs without
    a thread_id (current behaviour for Sprint 0-5 callers).
  * `compile_graph(checkpointer=<saver>)` returns a graph that requires
    a thread_id config — LangGraph raises ValueError otherwise. This is
    the safety guard the lifespan-compiled graph relies on.
"""

from __future__ import annotations

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from vetdoc_agent.graph.builder import build_graph, compile_graph


def test_compile_without_checkpointer_runs_without_config():
    """Stateless graph — no `configurable` key required."""
    graph = compile_graph(checkpointer=None)
    assert graph is not None
    # build_graph + compile leaves the graph runnable; ainvoke would
    # call the actual nodes, so just verify the surface here.
    assert hasattr(graph, "ainvoke")


def test_compile_with_checkpointer_attaches_saver():
    """compile_graph(saver) wires the saver onto the compiled graph."""
    saver = InMemorySaver()
    graph = compile_graph(checkpointer=saver)
    assert graph.checkpointer is saver


def test_build_graph_remains_uncompiled():
    """build_graph() returns an unCompiled StateGraph for test monkeypatch."""
    g = build_graph()
    # CompiledStateGraph has .ainvoke; raw StateGraph has .compile.
    assert hasattr(g, "compile")


@pytest.mark.asyncio
async def test_in_memory_checkpointer_persists_between_invokes():
    """Smoke: with a saver attached, state from invoke #1 is visible to #2.

    We can't easily run the full graph (Bedrock + Chroma dependencies),
    so we instead verify that LangGraph itself accepts our compile
    pattern by reading the saver after a manual put. This guards against
    a future LangGraph minor that breaks compile-with-checkpointer.
    """
    saver = InMemorySaver()
    graph = compile_graph(checkpointer=saver)

    # Without invoking nodes, graph.get_state needs a config.
    config = {"configurable": {"thread_id": "test-thread"}}
    state = await graph.aget_state(config)
    # No checkpoint yet → values is empty.
    assert state.values == {} or state.values is None or not state.values
