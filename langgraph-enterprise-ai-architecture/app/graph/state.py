"""Shared LangGraph state.

Illustrative reference — shows the state shape every node reads/writes.
"""
from __future__ import annotations

from typing import Annotated, Optional, TypedDict

from langgraph.graph.message import add_messages


class SubQuestion(TypedDict):
    id: str
    text: str


class ToolCall(TypedDict):
    sub_question_id: str
    tool_name: str
    args: dict
    missing_args: list[str]
    result: Optional[dict]


class AgentState(TypedDict):
    # session_id doubles as the LangGraph thread_id (memory key).
    session_id: str
    user_query: str

    # `add_messages` accumulates conversation history across turns on the thread.
    messages: Annotated[list, add_messages]

    sub_questions: list[SubQuestion]
    tool_plan: list[ToolCall]
    tool_results: list[dict]
    final_response: str
