"""Actual HTTP fixture through the sample frontend, not a mock browser or a live account."""
import contextlib
import http.client as http_client
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent


def http(port, path, data=None, headers=None):
    conn = http_client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        opts = dict(headers or {})
        if data is not None:
            opts["Content-Type"] = "application/json"
        conn.request("POST" if data is not None else "GET", path,
                     None if data is None else json.dumps(data, ensure_ascii=False).encode(), opts)
        res = conn.getresponse()
        raw = res.read()
        val = json.loads(raw) if "application/json" in res.getheader("Content-Type", "") else raw
        return res.status, val, res.getheader("Set-Cookie", "")
    finally:
        conn.close()


def start(stack, cmd, env):
    proc = subprocess.Popen([sys.executable, "-B", *map(str, cmd)], env=env, cwd=ROOT,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def cleanup():
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.communicate(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate(timeout=5)

    stack.callback(cleanup)
    first = proc.stdout.readline().strip()
    if "http://127.0.0.1:" not in first:
        raise RuntimeError("合成服务未正常启动。")
    return int(first.rsplit(":", 1)[1].strip("/"))


def ok(result):
    status, obj, _ = result
    if status != 200 or obj.get("ok") is not True:
        raise AssertionError((status, obj))
    return obj


class FrontendFixture(unittest.TestCase):
    def test_frontend_dispatch_two_routes_one_original_scene(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("THEATER_")}
        admin_key, frontend_key = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        env["THEATER_ADMIN_KEY"] = admin_key
        with contextlib.ExitStack() as stack:
            base = stack.enter_context(tempfile.TemporaryDirectory(dir=os.environ.get("THEATER_TEST_ROOT")))
            theater = start(stack, [ROOT / "theater.py", "--data", Path(base) / "empty-data", "--port", "0"], env)
            frontend = start(stack, [ROOT / "examples/frontend/server.py", "--port", "0"],
                             {**env, "THEATER_EXAMPLE_KEY": frontend_key,
                              "THEATER_EXAMPLE_UPSTREAM": f"http://127.0.0.1:{theater}"})
            self.assertNotEqual(theater, frontend, "独立进程 / 独立入口")
            hs, _, tc = http(theater, "/api/login", {"key": admin_key})
            self.assertEqual(hs, 200)
            th = {"Cookie": tc.split(";", 1)[0]}
            self.assertEqual(http(frontend, "/example/state")[0], 401)
            s, markup, _ = http(frontend, "/")
            self.assertEqual(s, 200)
            self.assertNotIn(admin_key.encode(), markup)
            self.assertNotIn(frontend_key.encode(), markup)
            self.assertEqual(http(frontend, "/example/session", {"key": frontend_key},
                                  {"Origin": "https://fixture.invalid"})[0], 403)
            origin = {"Origin": f"http://127.0.0.1:{frontend}"}
            self.assertEqual(http(frontend, "/example/session", {"key": admin_key}, origin)[0], 401)
            status, _, cookie = http(frontend, "/example/session", {"key": frontend_key}, origin)
            self.assertEqual(status, 200)
            self.assertIn("HttpOnly", cookie)
            self.assertNotIn(tc.split(";", 1)[0], cookie)
            front = {"Cookie": cookie.split(";", 1)[0], **origin}
            self.assertEqual(http(frontend, "/api/agents", {"name": "不会被转发"}, front)[0], 404)
            self.assertEqual(http(frontend, "/example/state?path=%2Fapi%2Fagents", None, front)[0], 400)
            story = ok(http(theater, "/api/scripts", {"title": "虚构渡口"}, th))
            original = story["scene_id"]
            other = ok(http(theater, "/api/scenes", {"script_id": story["script_id"], "parent_id": original,
                           "title": "不是原幕", "setup": "其他幕仅用于区别"}, th))["scene_id"]
            person = ok(http(theater, "/api/agents", {"name": "纸鸢"}, th))
            role = ok(http(theater, "/api/roles/generate", {"scene_id": original, "mode": "demo"}, th))
            self.assertEqual(role["status"], "draft")
            before = ok(http(frontend, "/example/state?scene_id=" + original, None, front))
            self.assertNotIn("roles", before)
            self.assertNotIn(person["token"], str(before))
            payload = {"scene_id": original, "agent_ids": [person["agent_id"]], "instruction": "请留一句", "request_id": secrets.token_urlsafe(18)}
            self.assertEqual(http(frontend, "/example/dispatch", {**payload, "upstream_path": "/api/agents"}, front)[0], 400)
            first = ok(http(frontend, "/example/dispatch", payload, front))
            again = ok(http(frontend, "/example/dispatch", payload, front))
            self.assertEqual(first["jobs"], again["jobs"])
            self.assertTrue(again["replayed"])
            at_other = ok(http(frontend, "/example/state?scene_id=" + other, None, front))
            self.assertEqual(at_other["lines"], [])
            auth = {"Authorization": "Bearer " + person["token"]}
            claim = ok(http(theater, "/api/agent/claim", {}, auth))["job"]
            self.assertEqual(claim["scene_id"], original)
            result = ok(http(theater, "/api/agent/submit", {"job_id": claim["job_id"],
                        "claim_token": claim["claim_token"], "text": "我在渡口等你。"}, auth))
            shown = ok(http(frontend, "/example/state?scene_id=" + original, None, front))
            self.assertEqual([(line["id"], line["text"]) for line in shown["lines"]],
                             [(result["line_id"], "我在渡口等你。")])
            self.assertEqual(shown["jobs"][0]["status"], "submitted")
            self.assertEqual(ok(http(frontend, "/example/state?scene_id=" + other, None, front))["lines"], [])
            self.assertEqual(ok(http(theater, "/api/state?scene_id=" + original, None, th))["lines"], shown["lines"])


class JoinedFrontendMCP(unittest.TestCase):
    def test_frontend_dispatch_and_actual_mcp_client_return_to_same_stage(self):
        try:
            import asyncio
            import httpx
            import socket
            from mcp import ClientSession
            from mcp.client.streamable_http import streamable_http_client
        except ImportError:
            self.skipTest("完整联合验收须安装 requirements-mcp.txt")
        env = {k: v for k, v in os.environ.items() if not k.startswith("THEATER_")}
        admin_key, frontend_key, bridge_key = (secrets.token_urlsafe(32) for _ in range(3))
        env["THEATER_ADMIN_KEY"] = admin_key
        with contextlib.ExitStack() as stack:
            base = stack.enter_context(tempfile.TemporaryDirectory(dir=os.environ.get("THEATER_TEST_ROOT")))
            theater = start(stack, [ROOT / "theater.py", "--data", Path(base) / "empty-data", "--port", "0"], env)
            frontend = start(stack, [ROOT / "examples/frontend/server.py", "--port", "0"],
                             {**env, "THEATER_EXAMPLE_KEY": frontend_key,
                              "THEATER_EXAMPLE_UPSTREAM": f"http://127.0.0.1:{theater}"})
            _, _, c = http(theater, "/api/login", {"key": admin_key})
            th = {"Cookie": c.split(";", 1)[0]}
            story = ok(http(theater, "/api/scripts", {"title": "两个入口·同一幕"}, th))
            one = story["scene_id"]
            two = ok(http(theater, "/api/scenes", {"script_id": story["script_id"], "parent_id": one,
                         "title": "下一幕", "setup": "不会流入戏单"}, th))["scene_id"]
            actor = ok(http(theater, "/api/agents", {"name": "接戏者"}, th))
            with socket.socket() as reserve:
                reserve.bind(("127.0.0.1", 0))
                rpc_port = reserve.getsockname()[1]
            child = subprocess.Popen([sys.executable, "-B", str(ROOT / "theater_mcp.py"), "--http-port", str(rpc_port)],
                        cwd=ROOT, env={**env, "THEATER_AGENT_TOKEN": actor["token"],
                                       "THEATER_MCP_KEY": bridge_key, "THEATER_BASE_URL": f"http://127.0.0.1:{theater}"},
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            stack.callback(lambda: (child.terminate(), child.wait(timeout=8)) if child.poll() is None else None)
            origin = {"Origin": f"http://127.0.0.1:{frontend}"}
            s, _, c = http(frontend, "/example/session", {"key": frontend_key}, origin)
            self.assertEqual(s, 200)
            fh = {"Cookie": c.split(";", 1)[0], **origin}
            d = ok(http(frontend, "/example/dispatch", {"scene_id": one, "agent_ids": [actor["agent_id"]],
                    "instruction": "灯还亮着吗？", "request_id": secrets.token_urlsafe(18)}, fh))
            target = f"http://127.0.0.1:{rpc_port}/mcp"

            async def call_mcp():
                async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
                    for _ in range(50):
                        if child.poll() is not None:
                            self.fail("MCP 桥没有正常启动")
                        try:
                            self.assertEqual((await client.get(target)).status_code, 401)
                            break
                        except httpx.ConnectError:
                            await asyncio.sleep(.1)
                    client.headers["Authorization"] = "Bearer " + bridge_key
                    async with streamable_http_client(target, http_client=client) as (read, write, _):
                        async with ClientSession(read, write) as session:
                            init = await session.initialize()
                            self.assertEqual({x.name for x in (await session.list_tools()).tools},
                                             {"theater_poll", "theater_claim", "theater_submit"})
                            c = await session.call_tool("theater_claim", {})
                            self.assertFalse(c.isError)
                            job = c.structuredContent["job"]
                            self.assertEqual(job["job_id"], d["jobs"][0]["job_id"])
                            self.assertEqual(job["scene_id"], one)
                            self.assertNotIn("claim_token", job)
                            self.assertNotIn("不会流入戏单", str(job))
                            self.assertFalse(ok(http(frontend, "/example/state?scene_id=" + two, None, fh))["lines"])
                            args = {"job_id": job["job_id"], "text": "我留了一盏灯。"}
                            replied = await session.call_tool("theater_submit", args)
                            self.assertFalse(replied.isError)
                            state = replied.structuredContent
                            again = await session.call_tool("theater_submit", args)
                            self.assertEqual(state["line_id"], again.structuredContent["line_id"])
                            self.assertTrue(again.structuredContent["replayed"])
                            print("Official SDK negotiated MCP", init.protocolVersion)
                            return state

            result = asyncio.run(asyncio.wait_for(call_mcp(), timeout=22))
            one_view = ok(http(frontend, "/example/state?scene_id=" + one, None, fh))
            self.assertEqual([(line["id"], line["text"]) for line in one_view["lines"]],
                             [(result["line_id"], "我留了一盏灯。")])
            self.assertFalse(ok(http(frontend, "/example/state?scene_id=" + two, None, fh))["lines"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
