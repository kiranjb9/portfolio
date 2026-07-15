"""Internal LLM Gateway client.

Every model call in the system goes through here — a plain HTTP POST with prompt + params,
NOT a direct OpenAI/cloud SDK. Centralizes keys, logging, cost control, and guardrails.

Illustrative reference.
"""
from __future__ import annotations

import json
from typing import AsyncIterator

import httpx

from app.config import settings


async def complete(prompt: str, *, max_tokens: int = 512, temperature: float = 0.0,
                   response_format: str | None = None) -> dict | str:
    """Blocking-style completion. Returns parsed JSON when response_format='json'."""
    payload = {
        "prompt": prompt,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "model": settings.LLM_MODEL,
    }
    async with httpx.AsyncClient(timeout=settings.LLM_TIMEOUT) as client:
        resp = await client.post(
            f"{settings.LLM_GATEWAY_URL}/v1/completions",
            headers={"Authorization": f"Bearer {settings.LLM_GATEWAY_KEY}"},
            json=payload,
        )
        resp.raise_for_status()
        text = resp.json()["text"]
    return json.loads(text) if response_format == "json" else text


async def stream(prompt: str, *, max_tokens: int = 1500,
                 temperature: float = 0.2) -> AsyncIterator[str]:
    """Streaming completion — yields tokens as the gateway produces them."""
    payload = {
        "prompt": prompt,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "model": settings.LLM_MODEL,
        "stream": True,
    }
    async with httpx.AsyncClient(timeout=None) as client:
        async with client.stream(
            "POST",
            f"{settings.LLM_GATEWAY_URL}/v1/completions",
            headers={"Authorization": f"Bearer {settings.LLM_GATEWAY_KEY}"},
            json=payload,
        ) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line or line.startswith(":"):
                    continue
                data = line.removeprefix("data: ")
                if data == "[DONE]":
                    break
                yield json.loads(data)["token"]


def parse_sub_questions(raw: dict | str) -> list[dict]:
    """Normalize the decompose LLM output into [{id, text}, ...]."""
    data = raw if isinstance(raw, dict) else json.loads(raw)
    return [{"id": str(i), "text": q} for i, q in enumerate(data["sub_questions"])]
