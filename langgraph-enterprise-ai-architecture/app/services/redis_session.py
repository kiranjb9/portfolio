"""Redis-backed session helpers + the LangGraph checkpointer factory.

Redis does double duty here:
  1. Conversation memory (the `messages` history keyed by session_id).
  2. The LangGraph checkpoint store, which is what makes cross-request interrupt()/resume
     durable.

Illustrative reference.
"""
from __future__ import annotations

from langgraph.checkpoint.redis import RedisSaver

from app.config import settings


def make_checkpointer() -> RedisSaver:
    """Compile-time dependency for build_graph(). thread_id == session_id."""
    return RedisSaver.from_conn_string(settings.REDIS_URL)


# The checkpointer already persists `messages` per thread, so most apps don't need manual
# history I/O. These helpers exist for cases where you want to read/trim history directly
# (e.g. windowing before sending to the gateway).

def history_key(session_id: str) -> str:
    return f"session:{session_id}:messages"


async def window_history(messages: list, *, keep_last: int = 12) -> list:
    """Keep the last K turns; older turns should be summarized upstream to bound tokens."""
    return messages[-keep_last:]
