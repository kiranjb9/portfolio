"""Request/response schemas for the FastAPI surface. Illustrative reference."""
from __future__ import annotations

from pydantic import BaseModel


class ChatRequest(BaseModel):
    session_id: str
    query: str


class ResumeRequest(BaseModel):
    session_id: str
    values: dict  # the params the user supplied for the missing args
