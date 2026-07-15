# Tool-Based Enterprise AI — Reference Architecture

A reference design for a **tool-based enterprise AI assistant**: a user talks to a UI,
the UI hits a **FastAPI** backend, and the request is orchestrated by a **LangGraph**
state machine that decomposes the question, picks the right tools over **FastMCP**,
asks the user for any missing parameters, runs the tools, and **streams** a
nicely-formatted answer back to the UI.

Memory is held in **Redis** (per-session), and every LLM call goes through an internal
**LLM Gateway** (a plain `POST` with `prompt` / `max_tokens` / params), not a direct
OpenAI/cloud SDK.

> This repo is documentation + reference pseudocode meant to be readable in an interview.
> The `app/` code is illustrative — it shows structure and the LangGraph wiring, not a
> production deployment.

---

## 1. The 10,000-ft view

```mermaid
flowchart LR
    UI["Web UI<br/>(chat, streaming)"]
    API["FastAPI backend<br/>/chat (SSE stream)"]
    LG["LangGraph<br/>orchestrator"]
    R[("Redis<br/>session memory")]
    MCP["FastMCP servers<br/>(tools)"]
    GW["LLM Gateway<br/>(internal POST API)"]

    UI -->|"user query + session_id"| API
    API -->|"invoke / resume"| LG
    LG <-->|"checkpoint state<br/>(thread = session_id)"| R
    LG -->|"list_tools / call_tool"| MCP
    LG -->|"prompt, max_tokens, ..."| GW
    GW -->|"completion"| LG
    LG -->|"token stream + status events"| API
    API -->|"SSE / chunked stream"| UI
```

Four external dependencies, each with one job:

| Component | Responsibility | Why it's separate |
|---|---|---|
| **FastAPI** | HTTP surface, auth, SSE streaming, resume-on-input | Thin transport layer; no business logic |
| **LangGraph** | The workflow (decompose → select → ask → execute → format) | Explicit, debuggable, resumable state machine |
| **Redis** | Conversation history + paused-graph state per session | LLM "remembers"; graph can pause for user input |
| **FastMCP** | Tool registry + execution (each domain = its own MCP server) | Tools are decoupled, discoverable, independently deployable |
| **LLM Gateway** | Every model call (governance, keys, logging, cost control) | One choke point for compliance in an enterprise |

---

## 2. The LangGraph flow

This is the heart of the design. The graph is a `StateGraph` whose nodes each do one
step and hand a shared `AgentState` to the next.

```mermaid
flowchart TD
    START([START]) --> DECOMP

    DECOMP["🧩 decompose_query<br/>LLM splits the query into<br/>independent sub-questions"]
    DECOMP --> SELECT

    SELECT["🔧 select_tools<br/>FastMCP.list_tools() → give tool<br/>catalog to LLM → per sub-question<br/>choose tool + extract args"]
    SELECT --> GATE{"missing required<br/>args?"}

    GATE -->|"yes"| ASK["🙋 collect_missing_args<br/>interrupt() → ask UI for the<br/>missing params, store partial args"]
    ASK -->|"user replies<br/>(Command resume)"| SELECT

    GATE -->|"no, all args ready"| EXEC["⚙️ execute_tools<br/>loop sub-questions →<br/>FastMCP.call_tool() →<br/>collect every result"]

    EXEC --> GEN["📝 generate_response<br/>LLM formats results into<br/>tables / structure the UI wants"]
    GEN --> END([END → stream to UI])
```

### Step by step

1. **`decompose_query`** — the raw user prompt goes to the LLM with an instruction like
   *"break this into the minimum set of independent, answerable sub-questions; return JSON."*
   A simple question yields one sub-question; a complex one ("compare Q2 revenue for
   region A and B and list the top 3 accounts") yields several.

2. **`select_tools`** — call `FastMCP.list_tools()` to get every tool **with its
   description and input schema**. Hand that catalog to the LLM and, per sub-question, ask
   it to (a) choose the single best tool and (b) fill in the arguments it can infer from
   the conversation. Output is a **tool plan**: `[{sub_question, tool_name, args, missing_args}]`.

3. **`missing args?` gate** — a conditional edge. If any tool in the plan is missing a
   required argument, route to `collect_missing_args`; otherwise go straight to execution.

4. **`collect_missing_args`** (human-in-the-loop) — this node calls LangGraph's
   `interrupt()`. The graph **pauses**, its state is checkpointed to Redis, and FastAPI
   returns a prompt to the UI ("Which date range?"). When the user answers, FastAPI
   **resumes** the graph with `Command(resume=...)`, the args are merged into state, and we
   loop back to re-validate. This is why Redis matters: the paused graph lives there until
   the human replies.

5. **`execute_tools`** — with a complete plan, loop through the sub-questions and call
   `FastMCP.call_tool(name, args)` for each (independent calls can run concurrently).
   Collect all raw results into state.

6. **`generate_response`** — send the collected results back to the LLM with formatting
   instructions ("render as a markdown table with these columns, add a one-line summary").
   This node is what gets **token-streamed** to the UI.

7. **END** — the final answer (and the full turn) is appended to the Redis-backed message
   history so the next turn "remembers" it.

---

## 3. Why streaming (and how)

The UI does **not** make one blocking call and wait. FastAPI returns a **Server-Sent
Events (SSE)** stream, and LangGraph feeds it two kinds of events:

- **status events** (`stream_mode="updates"`) — "Breaking down your question…",
  "Calling `sales_report`…" — so the UI can show progress per node.
- **token events** (`stream_mode="messages"`) — the `generate_response` node's tokens,
  streamed as they're produced.
- **an interrupt event** — when the graph pauses for missing args, the stream emits a
  `needs_input` event carrying which params are needed; the UI shows a form, and the next
  request resumes the graph.

```mermaid
sequenceDiagram
    participant UI
    participant API as FastAPI
    participant G as LangGraph
    participant R as Redis
    participant M as FastMCP
    participant L as LLM Gateway

    UI->>API: POST /chat {query, session_id}
    API->>G: astream(state, thread=session_id)
    G->>R: load history / checkpoint
    G->>L: decompose_query
    L-->>G: sub-questions
    API-->>UI: SSE: status "analyzing…"
    G->>M: list_tools()
    M-->>G: tool catalog
    G->>L: select tool + args
    alt missing required args
        G->>R: checkpoint (paused)
        API-->>UI: SSE: needs_input {params}
        UI->>API: POST /chat/resume {session_id, values}
        API->>G: Command(resume=values)
    end
    G->>M: call_tool(...) xN
    M-->>G: results
    G->>L: generate_response (stream)
    L-->>API: tokens…
    API-->>UI: SSE: token stream → done
```

---

## 4. Repo layout

```
langgraph-enterprise-ai-architecture/
├── README.md                  ← you are here
├── docs/
│   ├── architecture.md        ← deeper component & deployment notes
│   ├── langgraph-flow.md      ← the graph in detail (state, nodes, edges)
│   └── interview-notes.md     ← talking points, trade-offs, likely Q&A
├── app/                       ← illustrative reference implementation
│   ├── main.py                ← FastAPI + SSE streaming + resume endpoint
│   ├── config.py
│   ├── schemas.py
│   ├── graph/
│   │   ├── state.py           ← AgentState (TypedDict)
│   │   ├── nodes.py           ← the 6 nodes
│   │   └── builder.py         ← StateGraph wiring + Redis checkpointer
│   └── services/
│       ├── llm_gateway.py     ← POST-based LLM client
│       ├── mcp_client.py      ← FastMCP client (list_tools / call_tool)
│       └── redis_session.py   ← message history helpers
└── requirements.txt
```

---

## 5. The 60-second interview version

> "The UI hits a **FastAPI** endpoint that streams over SSE. The request is orchestrated by
> a **LangGraph** state machine. First node uses the LLM to **decompose** the query into
> sub-questions. Second node pulls the **FastMCP** tool catalog and has the LLM pick a tool
> and arguments per sub-question. If any required argument is missing, a conditional edge
> routes to a **human-in-the-loop** node that uses LangGraph's `interrupt()` — the graph
> pauses, its state is checkpointed in **Redis**, and we ask the user; when they answer we
> resume with `Command(resume=...)`. Once every tool has its args, an execution node loops
> the tools over FastMCP and collects results, and a final node has the LLM **format** them
> into tables. That final node is token-streamed back through FastAPI to the UI. All LLM
> calls go through our internal **LLM Gateway** — a plain POST with prompt and params — and
> Redis holds the per-session history keyed by `session_id`, which is also the LangGraph
> `thread_id`, so the assistant remembers earlier turns."

See [`docs/interview-notes.md`](docs/interview-notes.md) for the questions an interviewer
will actually push on (why LangGraph over a plain loop, how HITL resume works, concurrency,
failure handling).
