#!/usr/bin/env python3
"""Test MCP connection and search."""
import asyncio
import os

from mcp import ClientSession
from mcp.client.sse import sse_client

URL = os.environ.get("KNOWMCP_URL", "http://127.0.0.1:8001/sse")


async def main() -> None:
    async with sse_client(URL) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await session.list_tools()
            print("Available MCP tools:")
            for tool in tools.tools:
                print(f"  - {tool.name}: {tool.description}")

            print("\nTesting search...")
            result = await session.call_tool(
                "search",
                {"collection": "default", "query": "revenue", "limit": 2},
            )
            print(f"Search completed in {result.content[0].text[:200]}...")


if __name__ == "__main__":
    asyncio.run(main())
