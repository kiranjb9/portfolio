# Architecture — components & deployment

## Component responsibilities

### FastAPI (transport)
- Terminates HTTP, does auth/authz, rate limiting.
- Exposes a streaming `/chat` endpoint (SSE) and a `/chat/resume` endpoint for
  human-in-the-loop replies.
- Translates LangGraph events into SSE frames. Holds **no** business logic — if you
  deleted FastAPI and put the graph behind a CLI, nothing about the workflow would change.

### LangGraph (orchestration)
- The `StateGraph` described in [`langgraph-flow.md`](langgraph-flow.md).
- Compiled with a **Redis checkpointer**, which gives us (a) per-session memory and
  (b) durable pause/resume for `interrupt()`.
- Nodes are pure-ish functions of state → state-delta; easy to unit-test in isolation.

### Redis (state & memory)
Two roles, one store:
1. **Conversation memory** — the `messages` list on each thread, so the LLM has context.
2. **Checkpoint store** — the full `AgentState` at each super-step, which is what makes
   cross-request `interrupt()`/resume possible.

Keying: `thread_id = session_id`. TTLs expire idle sessions. For scale you can front this
with Redis Cluster; the checkpointer only needs get/set on a key namespace.

### FastMCP (tools)
- Each business domain is its own MCP server (e.g. `sales`, `hr`, `inventory`), exposing
  tools with **name + description + JSON input schema**.
- The orchestrator uses one **FastMCP client** to `list_tools()` (for the LLM's catalog)
  and `call_tool()` (for execution).
- Adding a capability = adding a tool to an MCP server. No orchestrator change needed —
  the new tool simply shows up in the next `list_tools()`.

### LLM Gateway (model access)
- All completions go through an internal HTTP gateway: `POST { prompt, max_tokens, temperature, ... } → { text }`, plus a streaming variant.
- Centralizes API keys, model routing, logging, cost attribution, PII redaction, and
  guardrails — the compliance requirements that make enterprises forbid direct
  OpenAI/cloud SDK calls from app code.
- We wrap it in a tiny client (`services/llm_gateway.py`) so nodes call
  `llm_gateway.complete(...)` / `llm_gateway.stream(...)` and never know the transport.

## Request lifecycle (happy path)

1. UI `POST /chat {query, session_id}`.
2. FastAPI opens an SSE response and calls `graph.astream(state, config={thread_id})`.
3. Nodes run: decompose → select → (gate) → execute → generate.
4. Status updates and, finally, response tokens stream out as SSE frames.
5. Final turn is appended to Redis-backed history; stream closes.

## Request lifecycle (missing-args path)

1. …up to `select_tools`, gate finds missing args → `collect_missing_args`.
2. `interrupt()` pauses; FastAPI emits an SSE `needs_input` frame and closes the stream.
3. UI renders a form; user submits → `POST /chat/resume {session_id, values}`.
4. FastAPI calls `graph.astream(Command(resume=values), config={thread_id})`; execution
   continues from the interrupt, loops back through `select_tools`, and proceeds.

## Failure handling (design intent)

| Failure | Handling |
|---|---|
| Tool call errors / times out | `execute_tools` captures per-tool errors into `result`; `generate_response` reports partial results instead of failing the whole turn |
| LLM returns malformed JSON | Parse-with-retry (one reprompt with the error), then fall back to a safe default |
| Missing args never provided | Interrupt has a bounded retry; after N asks, respond asking the user to restart with specifics |
| Redis unavailable | Degrade to stateless single-turn (no memory, no HITL) and surface a warning |
| Gateway 5xx / rate limit | Backoff + retry in the gateway client; circuit-break to a queued response |

## Scaling notes

- FastAPI workers are stateless — all session state is in Redis, so scale horizontally.
- LangGraph execution is per-request; concurrency inside a turn comes from
  `asyncio.gather` over independent sub-questions in `execute_tools`.
- FastMCP servers scale independently per domain; the client just needs their endpoints.
- The LLM Gateway is the shared bottleneck — size it and cache aggressively (prompt
  caching, dedupe identical tool-selection prompts).

## Deployment sketch

```mermaid
flowchart TB
    subgraph Edge
      UI[Web UI]
    end
    subgraph App["App tier (stateless, autoscaled)"]
      A1[FastAPI + LangGraph pod]
      A2[FastAPI + LangGraph pod]
    end
    subgraph State
      R[(Redis / Cluster)]
    end
    subgraph Tools["MCP tier"]
      T1[sales MCP]
      T2[hr MCP]
      T3[inventory MCP]
    end
    subgraph Model
      GW[LLM Gateway]
    end
    UI --> A1 & A2
    A1 & A2 <--> R
    A1 & A2 --> T1 & T2 & T3
    A1 & A2 --> GW
```
