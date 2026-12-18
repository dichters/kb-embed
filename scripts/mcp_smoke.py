#!/usr/bin/env python3
"""MCP 连通性冒烟测试：启动 kb-mcp 子进程，执行 initialize / tools/list / kb_list。

用法:
    .venv/bin/python scripts/mcp_smoke.py
    .venv/bin/python scripts/mcp_smoke.py --config /path/to/config.yaml

注意：通过 kb-mcp 访问配置中的数据目录（调用 kb_list 也会初始化 SQLite 元数据库），
请确保配置指向正确目录，避免误用默认的 ~/kb_data。
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import anyio
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


async def _run(command: str, env: dict[str, str]) -> None:
    params = StdioServerParameters(command=command, args=[], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = [tool.name for tool in tools.tools]
            print("tools:", ", ".join(names))
            result = await session.call_tool("kb_list", {})
            print("kb_list result:")
            for content in result.content:
                text = getattr(content, "text", None)
                if text is not None:
                    print(text)


def main() -> None:
    default_command = Path(__file__).resolve().parents[1] / ".venv" / "bin" / "kb-mcp"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--command", default=str(default_command), help="kb-mcp 可执行文件路径")
    parser.add_argument("--config", help="传给子进程的 KB_CONFIG 配置路径")
    args = parser.parse_args()

    env = dict(os.environ)
    if args.config:
        env["KB_CONFIG"] = args.config
    anyio.run(_run, args.command, env)


if __name__ == "__main__":
    main()
