"""Ask the MCP arm's server what it can do, before any agent runs (#437). Kept outside
agentbench/, which imports only the standard library.

    python benchmarks/mcp-agents/preflight.py SERVER_JSON

SERVER_JSON is one entry of an mcp.json "mcpServers" object: command, args and env. The
server starts as a trial starts it, answers get_capabilities over stdio, and stops. Prints
that reply's structured content as JSON. Needs the MCP SDK, which the server needs too.
"""
from __future__ import annotations

import json
import os
import sys

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def ask(server: dict) -> dict:
    params = StdioServerParameters(command=server["command"], args=server.get("args", []),
                                   env={**os.environ, **server.get("env", {})})
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        answer = await session.call_tool("get_capabilities", {})
        found = getattr(answer, "structured_content", None)  # the SDK 2.x name
        return found or getattr(answer, "structuredContent", None) or {}


def main() -> int:
    print(json.dumps(anyio.run(ask, json.loads(sys.argv[1]))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
