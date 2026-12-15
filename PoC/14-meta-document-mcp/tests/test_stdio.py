"""Use an actual client and server over stdio in an isolated project copy."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class StdioTests(unittest.IsolatedAsyncioTestCase):
    async def test_tools_without_credentials(self):
        with tempfile.TemporaryDirectory() as folder:
            shutil.copytree(Path(__file__).resolve().parents[1] / "meta_mcp", Path(folder) / "meta_mcp")
            shutil.copytree(Path(__file__).resolve().parents[1] / "examples", Path(folder) / "examples")
            params = StdioServerParameters(
                command=sys.executable, args=["-m", "meta_mcp.server"], cwd=folder
            )
            async with stdio_client(params) as streams, ClientSession(*streams) as client:
                await client.initialize()
                tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                self.assertEqual(
                    set(tools),
                    {
                        "list_models",
                        "analyze_sample",
                        "template_get",
                        "metadata_extract",
                        "metadata_validate",
                        "document_generate",
                    },
                )
                denied = await client.call_tool("template_get", {"template_id": "event", "version": 1})
                self.assertTrue(denied.isError)
                self.assertEqual(denied.structuredContent["code"], "ACCESS_DENIED")
                self.assertEqual(list(tools["analyze_sample"].inputSchema["properties"]), ["model"])
                result = await client.call_tool("list_models", {})
                self.assertFalse(result.isError)
                self.assertEqual(len(result.structuredContent["models"]), 3)
                self.assertTrue((await client.call_tool("analyze_sample", {})).isError)
