"""Thin MCP stdio client used by the smoke test and the verification workflow.

It launches agent/mcp_server.py as a subprocess and talks JSON-RPC over its
stdin/stdout through the official SDK client (ClientSession + stdio_client),
so every call here is a real protocol round trip, not a direct function call.
"""
from __future__ import annotations

import json
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator, TextIO

from mcp import ClientSession, StdioServerParameters, stdio_client

from simulator.paths import REPO_ROOT


@dataclass
class ToolCall:
    name: str
    is_error: bool
    structured: Any
    text: str


class McpTools:
    def __init__(self, session: ClientSession, init_result: Any) -> None:
        self.session = session
        self.init = init_result

    async def list_tools(self) -> list[Any]:
        return (await self.session.list_tools()).tools

    async def call(self, name: str, arguments: dict | None = None, timeout_s: float = 600.0) -> ToolCall:
        res = await self.session.call_tool(name, arguments or {}, read_timeout_seconds=timeout_s)
        text = "\n".join(getattr(c, "text", "") for c in res.content)
        return ToolCall(name=name, is_error=bool(res.is_error), structured=res.structured_content, text=text)

    async def call_ok(self, name: str, arguments: dict | None = None) -> dict:
        call = await self.call(name, arguments)
        if call.is_error:
            raise RuntimeError(f"MCP tool {name} failed: {call.text[:500]}")
        return call.structured if isinstance(call.structured, dict) else json.loads(call.text)


@asynccontextmanager
async def connect(env_extra: dict[str, str] | None = None, errlog: TextIO | None = None) -> AsyncIterator[McpTools]:
    params = StdioServerParameters(command=sys.executable, args=["-m", "agent.mcp_server"], cwd=str(REPO_ROOT),
                                   env=env_extra or None)
    async with stdio_client(params, errlog=errlog or sys.stderr) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            yield McpTools(session, init)
