# LangGraph flow — state, nodes, edges

This document is the detailed version of the graph. It's written as annotated pseudocode
so it reads top-to-bottom like the actual control flow.

## 1. Shared state

Every node reads and writes one typed dict. Keeping state explicit is the whole point of
LangGraph — you can inspect it at any checkpoint.

```python
from typing import Annotated, TypedDict, Optional
from langgraph.graph.message import add_messages

class SubQuestion(TypedDict):
    id: str
    text: str

class ToolCall(TypedDict):
    sub_question_id: str
    tool_name: str
    args: dict                 # args the LLM could fill in
    missing_args: list[str]    # required args still unknown
    result: Optional[dict]     # filled in by execute_tools

class AgentState(TypedDict):
    session_id: str                          # == LangGraph thread_id
    user_query: str
    messages: Annotated[list, add_messages]  # rolling conversation history
    sub_questions: list[SubQuestion]
    tool_plan: list[ToolCall]
    tool_results: list[dict]
    final_response: str
```

## 2. Nodes

### 2.1 decompose_query

```python
def decompose_query(state: AgentState) -> dict:
    prompt = DECOMPOSE_PROMPT.format(
        history=state["messages"],
        query=state["user_query"],
    )
    raw = llm_gateway.complete(prompt, max_tokens=512, response_format="json")
    subs = parse_sub_questions(raw)   # [{id, text}, ...]  (1..N items)
    return {"sub_questions": subs}
```

*A simple query → one sub-question. A compound query → several. Downstream code treats
both uniformly.*

### 2.2 select_tools

```python
def select_tools(state: AgentState) -> dict:
    catalog = mcp_client.list_tools()   # [{name, description, input_schema}, ...]

    plan: list[ToolCall] = []
    for sub in state["sub_questions"]:
        # Give the LLM the full catalog + this sub-question; ask for tool + args.
        decision = llm_gateway.complete(
            SELECT_TOOL_PROMPT.format(
                catalog=catalog,
                sub_question=sub["text"],
                known=state.get("tool_plan"),   # carry over already-collected args
            ),
            max_tokens=512,
            response_format="json",
        )
        tool_name, args = decision["tool"], decision["args"]

        required = required_params(catalog, tool_name)
        missing = [p for p in required if p not in args or args[p] in (None, "")]

        plan.append(ToolCall(
            sub_question_id=sub["id"],
            tool_name=tool_name,
            args=args,
            missing_args=missing,
            result=None,
        ))
    return {"tool_plan": plan}
```

*Note `known=state.get("tool_plan")`: when we loop back after collecting missing args, the
LLM sees what's already filled so it doesn't re-ask.*

### 2.3 The routing gate (conditional edge, not a node)

```python
def needs_more_args(state: AgentState) -> str:
    if any(tc["missing_args"] for tc in state["tool_plan"]):
        return "collect_missing_args"
    return "execute_tools"
```

### 2.4 collect_missing_args — human-in-the-loop

```python
from langgraph.types import interrupt

def collect_missing_args(state: AgentState) -> dict:
    # Gather everything we still need across all tools.
    asks = [
        {"tool": tc["tool_name"], "params": tc["missing_args"]}
        for tc in state["tool_plan"] if tc["missing_args"]
    ]

    # interrupt() pauses the graph. The value is surfaced to FastAPI/UI.
    # The graph's state is checkpointed to Redis until the user answers.
    user_values = interrupt({"needs_input": asks})

    # ---- execution resumes HERE when FastAPI calls Command(resume=user_values) ----
    plan = state["tool_plan"]
    for tc in plan:
        for p in list(tc["missing_args"]):
            if p in user_values:
                tc["args"][p] = user_values[p]
                tc["missing_args"].remove(p)
    return {"tool_plan": plan}
```

After this node we edge **back to `select_tools`** (cheap re-validation) so the gate can
confirm nothing is missing before executing. If the user still didn't supply something,
we interrupt again.

### 2.5 execute_tools

```python
import asyncio

async def execute_tools(state: AgentState) -> dict:
    async def run(tc):
        tc["result"] = await mcp_client.call_tool(tc["tool_name"], tc["args"])
        return tc

    # Independent sub-questions → run tools concurrently.
    plan = await asyncio.gather(*(run(tc) for tc in state["tool_plan"]))
    results = [{"sub_question_id": tc["sub_question_id"],
                "tool": tc["tool_name"],
                "result": tc["result"]} for tc in plan]
    return {"tool_plan": plan, "tool_results": results}
```

### 2.6 generate_response (streamed)

```python
async def generate_response(state: AgentState):
    prompt = RESPONSE_PROMPT.format(
        query=state["user_query"],
        results=state["tool_results"],
        format_spec=OUTPUT_FORMAT_SPEC,   # "markdown table w/ columns X, Y; 1-line summary"
    )
    # Streamed token-by-token; LangGraph forwards these to FastAPI via stream_mode="messages".
    chunks = []
    async for token in llm_gateway.stream(prompt, max_tokens=1500):
        chunks.append(token)
        yield token
    final = "".join(chunks)
    # add_messages reducer appends the turn to history (persisted via checkpointer).
    return {"final_response": final,
            "messages": [{"role": "assistant", "content": final}]}
```

## 3. Wiring the graph

```python
from langgraph.graph import StateGraph, START, END

def build_graph(checkpointer):
    g = StateGraph(AgentState)

    g.add_node("decompose_query", decompose_query)
    g.add_node("select_tools", select_tools)
    g.add_node("collect_missing_args", collect_missing_args)
    g.add_node("execute_tools", execute_tools)
    g.add_node("generate_response", generate_response)

    g.add_edge(START, "decompose_query")
    g.add_edge("decompose_query", "select_tools")

    g.add_conditional_edges(
        "select_tools",
        needs_more_args,
        {"collect_missing_args": "collect_missing_args",
         "execute_tools": "execute_tools"},
    )
    g.add_edge("collect_missing_args", "select_tools")  # re-validate after input
    g.add_edge("execute_tools", "generate_response")
    g.add_edge("generate_response", END)

    # Redis-backed checkpointer = session memory + pause/resume for interrupts.
    return g.compile(checkpointer=checkpointer)
```

## 4. Memory & threads

- `session_id` (from the UI) is used as the LangGraph **`thread_id`**.
- The **checkpointer** (Redis) persists `AgentState` after every node.
- The `add_messages` reducer on `messages` means each turn's history accumulates on the
  same thread, so the next request on that `session_id` starts with full context — that's
  how the assistant "remembers."
- Because state is checkpointed, an `interrupt()` can pause mid-graph across HTTP requests:
  request A pauses at `collect_missing_args`; request B (resume) picks up exactly there.
