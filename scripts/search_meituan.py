#!/usr/bin/env python3
"""Search the indexed meituan.pdf."""
import asyncio
import os
import sys

from mcp import ClientSession
from mcp.client.sse import sse_client

URL = os.environ.get("KNOWMCP_URL", "http://127.0.0.1:8001/sse")


async def main() -> None:
    query = sys.argv[1] if len(sys.argv) > 1 else "美团的业务模式"

    async with sse_client(URL) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            print(f"Searching for: {query}\n")
            result = await session.call_tool(
                "search",
                {"collection": "default", "query": query, "limit": 3},
            )

            # Write to file to avoid console encoding issues.
            with open("search_results.json", "w", encoding="utf-8") as handle:
                handle.write(result.content[0].text)

            print("Results written to search_results.json")


if __name__ == "__main__":
    asyncio.run(main())
