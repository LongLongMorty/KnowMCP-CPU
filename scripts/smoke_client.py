from __future__ import annotations

import asyncio
import sys

from mcp import ClientSession
from mcp.client.sse import sse_client

URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000/sse"


async def main() -> None:
    async with sse_client(URL) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print("tools:", [tool.name for tool in tools.tools])

            health = await session.call_tool("health", {})
            print("health:", health.content[0].text)

            added = await session.call_tool(
                "add_text",
                {
                    "collection": "smoke",
                    "text": "KnowMCP is a local knowledge base served over MCP.",
                    "source": "smoke.txt",
                },
            )
            print("add_text:", added.content[0].text)

            results = await session.call_tool(
                "search",
                {
                    "collection": "smoke",
                    "query": "local knowledge base",
                    "limit": 3,
                    "filter": "type=text",
                },
            )
            print("search:", results.content[0].text)

            across = await session.call_tool(
                "search_across",
                {
                    "collections": ["smoke", "default"],
                    "query": "local knowledge base",
                    "limit": 3,
                },
            )
            print("search_across:", across.content[0].text)

            stats = await session.call_tool(
                "collection_stats", {"collection": "smoke"}
            )
            print("stats:", stats.content[0].text)

            await session.call_tool(
                "delete_collection", {"name": "smoke"}
            )


if __name__ == "__main__":
    asyncio.run(main())
