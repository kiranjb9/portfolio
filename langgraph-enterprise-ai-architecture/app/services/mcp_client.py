"""FastMCP client wrapper.

Exposes the two operations the orchestrator needs: list the tool catalog (for the LLM to
choose from) and call a tool by name. Each business domain is its own MCP server; this
client can fan out across several.

Illustrative reference.
"""
from __future__ import annotations

from fastmcp import Client

from app.config import settings

# One client can be configured with multiple MCP server endpoints (sales, hr, inventory…).
_client = Client(settings.MCP_SERVERS)


async def list_tools() -> list[dict]:
    """Return [{name, description, input_schema}, ...] for every available tool."""
    async with _client:
        tools = await _client.list_tools()
    return [
        {"name": t.name, "description": t.description, "input_schema": t.inputSchema}
        for t in tools
    ]


async def call_tool(name: str, args: dict) -> dict:
    """Execute a single tool and return its structured result."""
    async with _client:
        result = await _client.call_tool(name, args)
    return result.data if hasattr(result, "data") else result


def required_params(catalog: list[dict], tool_name: str) -> list[str]:
    """Pull the list of required params from a tool's JSON input schema."""
    for tool in catalog:
        if tool["name"] == tool_name:
            return list(tool.get("input_schema", {}).get("required", []))
    return []
