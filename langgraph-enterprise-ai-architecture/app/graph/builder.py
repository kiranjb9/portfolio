"""Wire the StateGraph and compile it with a Redis checkpointer.

Illustrative reference.
"""
from __future__ import annotations

from langgraph.graph import StateGraph, START, END

from app.graph.state import AgentState
from app.graph.nodes import (
    decompose_query,
    select_tools,
    needs_more_args,
    collect_missing_args,
    execute_tools,
    generate_response,
)


def build_graph(checkpointer):
    g = StateGraph(AgentState)

    g.add_node("decompose_query", decompose_query)
    g.add_node("select_tools", select_tools)
    g.add_node("collect_missing_args", collect_missing_args)
    g.add_node("execute_tools", execute_tools)
    g.add_node("generate_response", generate_response)

    g.add_edge(START, "decompose_query")
    g.add_edge("decompose_query", "select_tools")

    # Missing required args? -> ask the user. Otherwise -> execute.
    g.add_conditional_edges(
        "select_tools",
        needs_more_args,
        {
            "collect_missing_args": "collect_missing_args",
            "execute_tools": "execute_tools",
        },
    )

    # After collecting input, re-validate through select_tools (may interrupt again).
    g.add_edge("collect_missing_args", "select_tools")
    g.add_edge("execute_tools", "generate_response")
    g.add_edge("generate_response", END)

    # Redis checkpointer = per-session memory + durable pause/resume for interrupt().
    return g.compile(checkpointer=checkpointer)
