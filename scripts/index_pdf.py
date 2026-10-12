#!/usr/bin/env python3
"""Index a PDF file into KnowMCP via the MCP SSE endpoint (async-aware)."""
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession
from mcp.client.sse import sse_client

URL = os.environ.get("KNOWMCP_URL", "http://127.0.0.1:8001/sse")


async def wait_task(session: ClientSession, task_id: str, interval: float = 1.0) -> dict:
    while True:
        result = await session.call_tool("task_status", {"task_id": task_id})
        task = json.loads(result.content[0].text)
        if task.get("status") in {"done", "error", "not_found"}:
            return task
        await asyncio.sleep(interval)


async def index_pdf(pdf_path: str, collection: str = "default") -> None:
    path = Path(pdf_path).expanduser().resolve()
    print(f"Indexing {path} into collection '{collection}'...")
    async with sse_client(URL) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "index_path",
                {"path": str(path), "collection": collection},
            )
            body = json.loads(result.content[0].text)
            if "task_id" in body:
                print("task:", body["task_id"], "status:", body.get("status"))
                task = await wait_task(session, body["task_id"])
                print("result:", json.dumps(task.get("result") or task.get("error"), ensure_ascii=False))
            else:
                print(json.dumps(body, ensure_ascii=False))


def main() -> None:
    pdf = sys.argv[1] if len(sys.argv) > 1 else "docs/meituan.pdf"
    collection = sys.argv[2] if len(sys.argv) > 2 else "default"
    asyncio.run(index_pdf(pdf, collection))


if __name__ == "__main__":
    main()
