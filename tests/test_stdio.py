import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport


SERVER = str(Path(__file__).resolve().parents[1] / "server.py")


def isolated_env(directory):
    path = Path(directory)
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": directory,
        "MIJIA_MCP_STATE_DIR": directory,
        "MIJIA_MCP_CONFIG": str(path / "config.toml"),
        "MIJIA_MCP_AUTH": str(path / "unused-auth.json"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }


class StdioTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_handshake_and_read_only_call(self):
        with tempfile.TemporaryDirectory() as directory:
            transport = StdioTransport(
                command=sys.executable, args=[SERVER], env=isolated_env(directory),
            )
            async with Client(transport, timeout=10) as client:
                tools = {tool.name for tool in await client.list_tools()}
                self.assertTrue({"login_status", "control_device"} <= tools)
                result = await client.call_tool("login_status", {})
                self.assertEqual(json.loads(result.content[0].text), {"ok": True, "status": "idle"})

    def test_server_refuses_to_start_on_quoted_control_flag(self):
        with tempfile.TemporaryDirectory() as directory:
            env = isolated_env(directory)
            Path(env["MIJIA_MCP_CONFIG"]).write_text('[control]\nenabled = "false"\n', encoding="utf-8")
            result = subprocess.run(
                [sys.executable, SERVER], env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=10, check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("control.enabled", result.stderr)
            self.assertEqual(result.stdout, "")
