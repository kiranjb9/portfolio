"""Configuration. Illustrative reference — reads from env in a real deployment."""
from __future__ import annotations

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # LLM Gateway
    LLM_GATEWAY_URL: str = "https://llm-gateway.internal"
    LLM_GATEWAY_KEY: str = "change-me"
    LLM_MODEL: str = "enterprise-default"
    LLM_TIMEOUT: float = 60.0

    # FastMCP — one or more MCP server endpoints (per domain)
    MCP_SERVERS: dict = {
        "sales": "https://mcp-sales.internal/mcp",
        "hr": "https://mcp-hr.internal/mcp",
        "inventory": "https://mcp-inventory.internal/mcp",
    }

    # Redis (memory + checkpoints)
    REDIS_URL: str = "redis://localhost:6379/0"

    class Config:
        env_file = ".env"


settings = Settings()
