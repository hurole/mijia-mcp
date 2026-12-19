"""Probe the installed command over stdio, not the checked-out source tree."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport


async def probe(source: str) -> None:
    uvx = shutil.which("uvx")
    if uvx is None:
        raise RuntimeError("uvx is not on PATH")
    if Path(source).is_file() or Path(source).is_dir():
        source = str(Path(source).resolve())
    cache = subprocess.check_output(["uv", "cache", "dir"], text=True).strip()
    with tempfile.TemporaryDirectory() as directory:
        state = Path(directory)
        transport = StdioTransport(
            command=uvx,
            args=["--python", sys.executable, "--from", source, "mijia-mcp"],
            cwd=directory,
            env={
                "PATH": os.environ.get("PATH", os.defpath),
                "HOME": directory,
                "UV_CACHE_DIR": cache,
                "MIJIA_MCP_STATE_DIR": directory,
                "MIJIA_MCP_CONFIG": str(state / "config.toml"),
                "MIJIA_MCP_AUTH": str(state / "unused-auth.json"),
            },
        )
        async with Client(transport, timeout=60, init_timeout=120) as client:
            names = {tool.name for tool in await client.list_tools()}
            if len(names) != 14 or not {"login_status", "control_device"} <= names:
                raise AssertionError(f"Unexpected MCP tools: {sorted(names)}")
            result = await client.call_tool("login_status", {})
            if json.loads(result.content[0].text) != {"ok": True, "status": "idle"}:
                raise AssertionError(f"Unexpected login status: {result.content[0].text}")
            print(f"uvx source {source}: {len(names)} MCP tools, login_status=idle")


if __name__ == "__main__":
    asyncio.run(probe(sys.argv[1]))
