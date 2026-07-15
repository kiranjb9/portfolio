"""Prompt templates for the three LLM steps. Illustrative reference — tune for your models."""
from __future__ import annotations

DECOMPOSE_PROMPT = """You are a planning assistant for an enterprise tool-using agent.
Given the conversation history and the latest user query, break the query into the MINIMUM
set of independent, individually-answerable sub-questions. A simple query yields exactly one.

Conversation history:
{history}

User query:
{query}

Return JSON: {{"sub_questions": ["...", "..."]}}
"""

SELECT_TOOL_PROMPT = """You select exactly one tool to answer a sub-question.

Available tools (name, description, input schema):
{catalog}

Already-collected tool calls (may contain args gathered from the user):
{known}

Sub-question:
{sub_question}

Choose the single best tool and fill in every argument you can infer. Do NOT invent tool
names outside the catalog. Leave unknown required arguments out.

Return JSON: {{"tool": "<tool_name>", "args": {{...}}}}
"""

RESPONSE_PROMPT = """Compose the final answer for the user from the collected tool results.

Original query:
{query}

Tool results:
{results}

Formatting requirements:
{format_spec}

Write a clear, well-structured answer. If a tool returned an error, note it and answer with
the partial results you have.
"""

OUTPUT_FORMAT_SPEC = (
    "Prefer a markdown table when comparing rows of data. Add a one-line summary above the "
    "table. Keep numbers formatted consistently. Be concise."
)
