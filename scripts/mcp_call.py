#!/usr/bin/env python3
"""Call a single KnowMCP MCP tool once and print the result.

Unlike ad-hoc per-query scripts, this is a reusable client: run it with any
tool/args, or import its helpers. It speaks standard MCP (SSE by default,
Streamable HTTP via --transport http).

Examples:
    python scripts/mcp_call.py --list
    python scripts/mcp_call.py health
    python scripts/mcp_call.py list_collections
    python scripts/mcp_call.py search '{"collection":"default","query":"abc","limit":3}'
    python scripts/mcp_call.py search '{"collection":"default","query":"abc"}' ^
        --transport http --url http://127.0.0.1:8001/mcp

Environment:
    KNOWMCP_URL         default http://127.0.0.1:8001/sse
    KNOWMCP_TRANSPORT   sse | http   (default: sse)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Call a KnowMCP MCP tool.")
    parser.add_argument("tool", nargs="?", help="tool name (omit to list tools)")
    parser.add_argument("args", nargs="?", default="{}", help="tool arguments as JSON")
    parser.add_argument(
        "--url",
        default=os.environ.get("KNOWMCP_URL", "http://127.0.0.1:8001/sse"),
        help="MCP endpoint (SSE /sse or Streamable HTTP /mcp)",
    )
    parser.add_argument(
        "--transport",
        default=os.environ.get("KNOWMCP_TRANSPORT", "sse"),
        choices=["sse", "http"],
    )
    parser.add_argument("--list", action="store_true", help="list available tools")
    return parser.parse_args()


async def run(args: argparse.Namespace) -> int:
    from mcp import ClientSession

    if args.transport == "http":
        from mcp.client.streamable_http import streamablehttp_client as connect
    else:
        from mcp.client.sse import sse_client as connect

    async with connect(args.url) as streams:
        read, write = streams[0], streams[1]
        async with ClientSession(read, write) as session:
            await session.initialize()
            if args.list or not args.tool:
                tools = await session.list_tools()
                for tool in tools.tools:
                    print(f"{tool.name}\t{tool.description or ''}")
                return 0
            try:
                params = json.loads(args.args) if args.args else {}
            except json.JSONDecodeError as exc:
                print(f"invalid JSON arguments: {exc}", file=sys.stderr)
                return 2
            result = await session.call_tool(args.tool, params)
            text = "\n".join(getattr(c, "text", "") for c in result.content or [])
            print(text)
            return 0


def main() -> None:
    raise SystemExit(asyncio.run(run(parse_args())))


if __name__ == "__main__":
    main()
