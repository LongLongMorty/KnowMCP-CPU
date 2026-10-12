#!/usr/bin/env python3
"""Force re-index a file into a KnowMCP collection (handles async task_id)."""
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession
from mcp.client.sse import sse_client

URL = os.environ.get("KNOWMCP_URL", "http://127.0.0.1:8001/sse")
DEFAULT_PATH = "docs/meituan.pdf"


async def wait_task(session: ClientSession, task_id: str, interval: float = 1.0) -> dict:
    while True:
        result = await session.call_tool("task_status", {"task_id": task_id})
        task = json.loads(result.content[0].text)
        if task.get("status") in {"done", "error", "not_found"}:
            return task
        await asyncio.sleep(interval)


async def main() -> None:
    target = Path(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PATH).expanduser().resolve()
    collection = sys.argv[2] if len(sys.argv) > 2 else "default"

    async with sse_client(URL) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            print(f"Force re-indexing {target} into '{collection}'...")
            result = await session.call_tool(
                "index_path",
                {"path": str(target), "collection": collection, "force": True},
            )
            body = json.loads(result.content[0].text)
            if "task_id" in body:
                print("task:", body["task_id"], "status:", body.get("status"))
                task = await wait_task(session, body["task_id"])
                print("result:", json.dumps(task.get("result") or task.get("error"), ensure_ascii=False))
            else:
                print(json.dumps(body, ensure_ascii=False))

            stats = await session.call_tool(
                "collection_stats", {"collection": collection}
            )
            print("\nCollection stats:")
            print(stats.content[0].text)


if __name__ == "__main__":
    asyncio.run(main())
