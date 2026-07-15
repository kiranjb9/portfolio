"""FastAPI surface: a streaming /chat endpoint and a /chat/resume endpoint for
human-in-the-loop replies.

The endpoint holds NO business logic — it only translates LangGraph events into SSE frames.

Illustrative reference.
"""
from __future__ import annotations

import json

from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from langgraph.types import Command

from app.graph.builder import build_graph
from app.services.redis_session import make_checkpointer
from app.schemas import ChatRequest, ResumeRequest

app = FastAPI(title="Enterprise Tool-Based AI")
graph = build_graph(make_checkpointer())


def _sse(event: str, data: dict | str) -> str:
    body = data if isinstance(data, str) else json.dumps(data)
    return f"event: {event}\ndata: {body}\n\n"


async def _run(stream_input, config):
    """Drive the graph and translate its events into SSE frames.

    - stream_mode="updates" -> per-node status + interrupt detection
    - stream_mode="messages" -> token stream from generate_response
    """
    async for mode, chunk in graph.astream(
        stream_input, config=config, stream_mode=["updates", "messages"]
    ):
        if mode == "updates":
            for node, payload in chunk.items():
                if node == "__interrupt__":
                    # Graph paused for missing args -> tell the UI what to collect.
                    yield _sse("needs_input", payload[0].value)
                    return
                yield _sse("status", {"node": node})
        elif mode == "messages":
            token, _meta = chunk
            if getattr(token, "content", None):
                yield _sse("token", token.content)
    yield _sse("done", "[DONE]")


@app.post("/chat")
async def chat(req: ChatRequest):
    config = {"configurable": {"thread_id": req.session_id}}
    init = {
        "session_id": req.session_id,
        "user_query": req.query,
        "messages": [{"role": "user", "content": req.query}],
    }
    return StreamingResponse(_run(init, config), media_type="text/event-stream")


@app.post("/chat/resume")
async def resume(req: ResumeRequest):
    """Called after the UI collects the missing params — resumes the paused graph."""
    config = {"configurable": {"thread_id": req.session_id}}
    return StreamingResponse(
        _run(Command(resume=req.values), config),
        media_type="text/event-stream",
    )
