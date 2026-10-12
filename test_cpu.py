#!/usr/bin/env python3
"""Smoke-test the CPU build over MCP SSE."""
import asyncio
import os

from mcp import ClientSession
from mcp.client.sse import sse_client

URL = os.environ.get("KNOWMCP_URL", "http://127.0.0.1:8001/sse")


async def main() -> None:
    async with sse_client(URL) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            print("Testing health...")
            health = await session.call_tool("health", {})
            print(health.content[0].text)

            print("\nAdding test text...")
            result = await session.call_tool(
                "add_text",
                {
                    "collection": "default",
                    "text": "这是一个测试文档。KnowMCP 是一个本地知识库检索服务。",
                    "source": "cpu_test",
                },
            )
            print(result.content[0].text)

            print("\nSearching...")
            search = await session.call_tool(
                "search",
                {"collection": "default", "query": "知识库", "limit": 1},
            )
            print(search.content[0].text[:300])


if __name__ == "__main__":
    asyncio.run(main())
