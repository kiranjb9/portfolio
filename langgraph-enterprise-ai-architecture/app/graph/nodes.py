"""The six LangGraph nodes.

Illustrative reference implementation. The prompts and parsing are stubbed to keep the
control flow front-and-center; swap in real prompts/validators for production.
"""
from __future__ import annotations

import asyncio

from langgraph.types import interrupt

from app.graph.state import AgentState, SubQuestion, ToolCall
from app.services import llm_gateway, mcp_client
from app.prompts import DECOMPOSE_PROMPT, SELECT_TOOL_PROMPT, RESPONSE_PROMPT, OUTPUT_FORMAT_SPEC


# 1. Break the query into independent, answerable sub-questions.
async def decompose_query(state: AgentState) -> dict:
    raw = await llm_gateway.complete(
        DECOMPOSE_PROMPT.format(history=state["messages"], query=state["user_query"]),
        max_tokens=512,
        response_format="json",
    )
    subs: list[SubQuestion] = llm_gateway.parse_sub_questions(raw)  # 1..N items
    return {"sub_questions": subs}


# 2. Per sub-question, pick a tool from the FastMCP catalog and extract args.
async def select_tools(state: AgentState) -> dict:
    catalog = await mcp_client.list_tools()  # [{name, description, input_schema}]

    plan: list[ToolCall] = []
    for sub in state["sub_questions"]:
        decision = await llm_gateway.complete(
            SELECT_TOOL_PROMPT.format(
                catalog=catalog,
                sub_question=sub["text"],
                known=state.get("tool_plan"),  # carry already-collected args on re-entry
            ),
            max_tokens=512,
            response_format="json",
        )
        tool_name, args = decision["tool"], decision.get("args", {})
        required = mcp_client.required_params(catalog, tool_name)
        missing = [p for p in required if not args.get(p)]

        plan.append(
            ToolCall(
                sub_question_id=sub["id"],
                tool_name=tool_name,
                args=args,
                missing_args=missing,
                result=None,
            )
        )
    return {"tool_plan": plan}


# Conditional edge: decide whether we still need input from the user.
def needs_more_args(state: AgentState) -> str:
    if any(tc["missing_args"] for tc in state["tool_plan"]):
        return "collect_missing_args"
    return "execute_tools"


# 3. Human-in-the-loop: pause, ask the UI for missing params, resume with the values.
def collect_missing_args(state: AgentState) -> dict:
    asks = [
        {"tool": tc["tool_name"], "params": tc["missing_args"]}
        for tc in state["tool_plan"]
        if tc["missing_args"]
    ]

    # interrupt() checkpoints state to Redis and pauses the graph. FastAPI resumes it with
    # Command(resume=user_values) once the user answers.
    user_values = interrupt({"needs_input": asks})

    plan = state["tool_plan"]
    for tc in plan:
        for p in list(tc["missing_args"]):
            if p in user_values:
                tc["args"][p] = user_values[p]
                tc["missing_args"].remove(p)
    return {"tool_plan": plan}


# 4. Run every tool (independent ones concurrently) and collect results.
async def execute_tools(state: AgentState) -> dict:
    async def run(tc: ToolCall) -> ToolCall:
        try:
            tc["result"] = await mcp_client.call_tool(tc["tool_name"], tc["args"])
        except Exception as exc:  # capture, don't fail the whole turn
            tc["result"] = {"error": str(exc)}
        return tc

    plan = list(await asyncio.gather(*(run(tc) for tc in state["tool_plan"])))
    results = [
        {"sub_question_id": tc["sub_question_id"], "tool": tc["tool_name"], "result": tc["result"]}
        for tc in plan
    ]
    return {"tool_plan": plan, "tool_results": results}


# 5. Format the collected results and STREAM the tokens out.
async def generate_response(state: AgentState):
    prompt = RESPONSE_PROMPT.format(
        query=state["user_query"],
        results=state["tool_results"],
        format_spec=OUTPUT_FORMAT_SPEC,
    )
    chunks: list[str] = []
    async for token in llm_gateway.stream(prompt, max_tokens=1500):
        chunks.append(token)
        yield token  # forwarded to FastAPI via stream_mode="messages"

    final = "".join(chunks)
    return {
        "final_response": final,
        "messages": [{"role": "assistant", "content": final}],
    }
