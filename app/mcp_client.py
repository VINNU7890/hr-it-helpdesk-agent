"""Real MCP stdio client connecting the LangGraph agent to app/mcp_server.py."""

from __future__ import annotations

import json
import os
import sys
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from app.config import get_settings


def _extract_tool_text(result: Any) -> str:
    parts: list[str] = []
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    return "\n".join(parts)


async def call_mcp_tool(tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Spawn the MCP Postgres server over stdio, perform handshake, invoke tool, return JSON."""
    settings = get_settings()
    env = os.environ.copy()
    env["DATABASE_URL"] = settings.database_url
    env["PYTHONPATH"] = str(settings.root_dir)
    env["PYTHONUNBUFFERED"] = "1"

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp_server"],
        env=env,
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(tool_name, arguments=arguments or {})
            raw_text = _extract_tool_text(result)
            if not raw_text:
                return {"error": f"Empty response from MCP tool {tool_name}"}
            try:
                return json.loads(raw_text)
            except json.JSONDecodeError:
                return {"raw": raw_text}


async def list_mcp_tools() -> list[dict[str, str]]:
    """Inspect all tools exposed by the MCP server over stdio."""
    settings = get_settings()
    env = os.environ.copy()
    env["DATABASE_URL"] = settings.database_url
    env["PYTHONPATH"] = str(settings.root_dir)

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp_server"],
        env=env,
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            resp = await session.list_tools()
            return [{"name": t.name, "description": (t.description or "").strip()} for t in resp.tools]
