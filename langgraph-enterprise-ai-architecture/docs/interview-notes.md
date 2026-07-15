# Interview notes — talking points & likely questions

## The story in one breath
UI → FastAPI (SSE) → LangGraph. Graph: **decompose** the query → **select tools** from the
FastMCP catalog → **ask** the user for missing args (human-in-the-loop via `interrupt()`,
paused state in Redis) → **execute** tools → **format** the answer → **stream** it back.
All model calls go through the internal **LLM Gateway**; Redis holds per-session memory
keyed by `session_id == thread_id`.

## Design decisions & the "why"

**Why LangGraph instead of a plain `while` loop / a chain?**
- The flow has branching (missing-args) and a **pause point that spans HTTP requests**.
  LangGraph gives explicit nodes/edges, a typed shared state, and a checkpointer that makes
  `interrupt()`/resume durable. A hand-rolled loop would reinvent all of that and be far
  harder to debug or observe.

**Why decompose the query first?**
- Enterprise questions are compound ("compare A and B, then list top 3"). Decomposition
  turns one messy prompt into N independent, tool-answerable sub-questions, which also
  unlocks concurrent tool execution and cleaner tool selection.

**Why FastMCP for tools instead of hardcoding functions?**
- Tools become **discoverable** (`list_tools()` returns name + description + schema) and
  **decoupled** — each domain team ships its own MCP server. Adding a capability doesn't
  touch the orchestrator. The LLM picks tools from the live catalog, so the system grows
  without redeploys of the graph.

**Why an LLM Gateway and not the OpenAI SDK directly?**
- Governance. One choke point for keys, model routing, logging, cost attribution, PII
  redaction, and guardrails. In a regulated enterprise, app code calling a public LLM SDK
  directly is usually a non-starter. Our nodes call `llm_gateway.complete/stream(...)` and
  stay transport-agnostic.

**Why Redis specifically?**
- It's doing double duty: conversation memory **and** the LangGraph checkpoint store. Both
  are get/set on a key namespace with TTLs, which Redis is ideal for, and it's fast enough
  to sit in the hot path of every node.

**Why streaming (SSE) rather than one response?**
- Perceived latency. The user sees "analyzing… calling sales_report…" then tokens as they
  generate, instead of staring at a spinner while N tool calls and 2–3 LLM calls run.

## Questions an interviewer will push on

**"How does the graph pause for user input across two separate HTTP requests?"**
- `collect_missing_args` calls `interrupt(payload)`. LangGraph checkpoints the whole state
  to Redis under `thread_id` and stops. Request A's SSE emits `needs_input` and closes.
  When the user answers, request B calls `graph.astream(Command(resume=values), thread_id)`
  — the graph rehydrates from the checkpoint and continues **from inside** the interrupt
  call. No state lives in the FastAPI process.

**"What if two sub-questions need the same tool, or tools are independent?"**
- Independent sub-questions run concurrently via `asyncio.gather` in `execute_tools`. If
  there were dependencies (one tool's output feeds another), you'd model that as ordering
  in the plan or as extra edges — but the described flow treats sub-questions as parallel.

**"How do you stop the LLM from hallucinating a tool that doesn't exist?"**
- Selection is constrained to the `list_tools()` catalog and validated against it; an
  unknown tool name is rejected and reprompted. Args are validated against the tool's JSON
  input schema before execution.

**"How is memory bounded so the context doesn't blow up?"**
- History is per-session in Redis with a TTL; you window/summarize older turns before
  sending to the gateway (e.g. keep last K turns + a running summary).

**"Where do failures get handled?"**
- Per-tool errors are captured into the result and the final node reports partial answers;
  malformed LLM JSON gets a single reprompt then a safe fallback; gateway errors retry with
  backoff in the gateway client. See `architecture.md` → Failure handling.

**"What would you change for higher scale?"**
- Cache tool-selection prompts, use prompt caching at the gateway, front Redis with a
  cluster, and move very heavy tools behind a queue so `execute_tools` doesn't block the
  stream.

## Whiteboard-in-30-seconds

```
UI ──SSE──> FastAPI ──> LangGraph
                          │
          ┌───────────────┼───────────────────────────┐
      decompose ─> select_tools ─(missing?)─> ask user ─┘ (interrupt→Redis)
                          │ (ready)
                       execute_tools ──> generate_response ──stream──> UI
                          │                     │
                        FastMCP              LLM Gateway
   memory + checkpoints: Redis (thread_id = session_id)
```
