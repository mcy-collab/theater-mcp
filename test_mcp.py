"""Exercise official MCP client against real child processes and loopback theater."""
import asyncio
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import unittest

import test_theater as fixtures

try:
    import httpx
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.client.streamable_http import streamable_http_client
except ImportError:
    raise unittest.SkipTest("须安装 requirements-mcp.txt 才能验证 MCP")

ENTRY = str(Path(__file__).with_name("theater_mcp.py").resolve())


class MCP(unittest.TestCase):
    def setUp(self):
        f = fixtures.Integration()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.f = f
        self.scene, self.other = f.setup_story()
        a, b = f.reg("甲机"), f.reg("乙机")
        self.env = {"THEATER_AGENT_TOKEN": a["token"],
                    "THEATER_BASE_URL": f"http://127.0.0.1:{f.server.server_port}"}
        for who, scene in [(b, self.other), (a, self.scene)]:
            f.call("/api/dispatch", {"scene_id": scene["scene_id"], "agent_ids": [who["agent_id"]],
                                     "request_id": secrets.token_hex(12), "instruction": "接戏"}, op=True)

    async def check(self, streams):
        async with ClientSession(*streams[:2]) as client:
            await client.initialize()
            self.assertEqual({tool.name for tool in (await client.list_tools()).tools},
                             {"theater_poll", "theater_claim", "theater_submit"})
            async def run(name, **kw):
                result = await client.call_tool("theater_" + name, kw)
                self.assertFalse(result.isError, result.content)
                return result.structuredContent
            self.assertEqual(len((await run("poll"))["jobs"]), 1)
            job = (await run("claim"))["job"]
            self.assertNotIn("claim_token", job)
            self.assertNotIn("另一幕", str(job))
            self.assertEqual(job["scene_id"], self.scene["scene_id"])
            self.lines(self.other)
            args = dict(job_id=job["job_id"], text="夜航")
            first = await run("submit", **args)
            self.assertEqual(first["line_id"], (await run("submit", **args))["line_id"])
            self.assertTrue((await client.call_tool("theater_submit", dict(args, text="另写"))).isError)
            self.assertIsNone((await run("claim"))["job"])
            self.assertEqual(self.lines(self.scene), ["只属于开场。", "夜航"])
            self.assertEqual(self.lines(self.other), ["另一幕的隐私句。"])

    def lines(self, scene):
        return [x["text"] for x in self.f.call("/api/state?scene_id="+scene["scene_id"], op=True)["lines"]]

    def test_stdio(self):
        async def go():
            async with stdio_client(StdioServerParameters(command=sys.executable, args=[ENTRY], env=self.env)) as pair:
                await self.check(pair)
        asyncio.run(asyncio.wait_for(go(), 30))

    def test_streamable_http(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        key = secrets.token_urlsafe(32)
        url = f"http://127.0.0.1:{port}/mcp"
        proc = subprocess.Popen([sys.executable, ENTRY, "--http-port", str(port)],
                                env={**os.environ, **self.env, "THEATER_MCP_KEY": key})
        async def go():
            async with httpx.AsyncClient(trust_env=False) as http:
                for _ in range(200):
                    if proc.poll() is not None:
                        self.fail("MCP 启动失败")
                    try:
                        self.assertEqual((await http.get(url)).status_code, 401)
                        break
                    except httpx.ConnectError:
                        await asyncio.sleep(.1)
                http.headers["Authorization"] = "Bearer " + key
                self.assertEqual((await http.get(url, headers={"Origin": "http://localhost"})).status_code, 403)
                async with streamable_http_client(url, http_client=http) as triple:
                    await self.check(triple)
        try:
            asyncio.run(asyncio.wait_for(go(), 30))
        finally:
            proc.terminate()
            proc.wait(timeout=5)
