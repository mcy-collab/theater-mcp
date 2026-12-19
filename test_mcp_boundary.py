"""Controlled TLS edge with two actual SDK bridges; no remote host or account."""
import asyncio
import contextlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import test_theater as fixtures

try:
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
except ImportError:
    raise unittest.SkipTest("须安装 requirements-mcp.txt 才能验证合成 TLS 边界")

ENTRY = str(Path(__file__).with_name("theater_mcp.py").resolve())
CERT_CONFIG = """
[req]
distinguished_name = name
prompt = no
x509_extensions = extensions
[name]
CN = localhost
[extensions]
subjectAltName = DNS:localhost,IP:127.0.0.1
basicConstraints = critical,CA:TRUE
keyUsage = critical,digitalSignature,keyEncipherment,keyCertSign
extendedKeyUsage = serverAuth
"""


class Edge(BaseHTTPRequestHandler):
    """Fixture only: TLS direct edge models the fixed route, not a deployable proxy."""
    def log_message(self, *args):
        pass

    def answer(self, code, body=b"", headers=()):
        self.send_response(code)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def transfer(self):
        if self.path != "/mcp":
            return self.answer(400 if self.path.startswith("/mcp?") else 404)
        length = self.headers.get("Content-Length", "0")
        if (not length.isascii() or not length.isdecimal() or len(length) > 8
                or int(length) > 128 * 1024 or self.headers.get("Transfer-Encoding")):
            return self.answer(413)
        allowed = {"authorization", "origin", "content-type", "accept", "mcp-protocol-version",
                   "mcp-session-id", "last-event-id"}
        h = [(k, v) for k, v in self.headers.raw_items() if k.lower() in allowed]
        if len([v for k, v in h if k.lower() == "authorization"]) > 1:
            return self.answer(401)
        body = self.rfile.read(int(length)) if int(length) else None
        conn = http.client.HTTPConnection("127.0.0.1", self.server.upstream, timeout=4)
        try:
            conn.request(self.command, "/mcp", body=body, headers=dict(h))
            r = conn.getresponse()
            pass_headers = [(k, v) for k, v in r.getheaders() if k.lower() in
                            {"content-type", "www-authenticate", "cache-control", "mcp-session-id"}]
            self.answer(r.status, r.read(), pass_headers)
        except OSError:
            self.answer(502)
        finally:
            conn.close()

    do_POST = do_GET = do_DELETE = transfer


def listen_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def bridge(base, token, key):
    port = listen_port()
    env = dict(os.environ)
    # Explicitly pass only test-local credentials and local backend endpoint.
    env.update(THEATER_BASE_URL=base, THEATER_AGENT_TOKEN=token, THEATER_MCP_KEY=key)
    p = subprocess.Popen([sys.executable, ENTRY, "--http-port", str(port)], env=env)
    try:
        yield p, port
    finally:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=5)


@contextlib.contextmanager
def edge(port, directory):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Edge)
    srv.daemon_threads = True
    srv.upstream = port
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(directory / "cert.pem", directory / "cert.key")
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    th = Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield "https://127.0.0.1:%s" % srv.server_port
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(4)


@contextlib.asynccontextmanager
async def client(url, http, versions):
    async with streamable_http_client(url, http_client=http) as triple:
        async with ClientSession(*triple[:2]) as conn:
            init = await conn.initialize()
            versions.add(init.protocolVersion)
            yield conn


class Boundary(unittest.TestCase):
    def test_tls_two_bridges_same_theater_all_routes_and_revocation(self):
        openssl = shutil.which("openssl")
        if not openssl:
            self.skipTest("合成 TLS 边界测试需要本机 OpenSSL")
        f = fixtures.Integration()
        self.addCleanup(f.doCleanups)
        f.setUp()
        main, branch = f.setup_story()
        alice, bob = f.reg("航标甲"), f.reg("航标乙")
        a_token, b_token = alice["token"], bob["token"]
        a_key, b_key = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        for who, place in ((alice, main), (bob, branch)):
            f.call("/api/dispatch", {"scene_id":place["scene_id"],"agent_ids":[who["agent_id"]],
                                     "request_id":secrets.token_hex(12),"instruction":"留一句临别的话"},op=True)
        b_url = "http://127.0.0.1:%s" % f.server.server_port
        with tempfile.TemporaryDirectory(dir=os.environ.get("THEATER_TEST_ROOT")) as p:
            d = Path(p)
            (d/"ext.cnf").write_text(CERT_CONFIG,encoding="ascii")
            subprocess.run([openssl,"req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                            "-config",str(d/"ext.cnf"),"-keyout",str(d/"cert.key"),"-out",str(d/"cert.pem")],
                           check=True,timeout=18,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            trust = ssl.create_default_context(cafile=str(d/"cert.pem"))
            self.assertTrue(trust.check_hostname)
            self.assertEqual(trust.verify_mode,ssl.CERT_REQUIRED)
            with bridge(b_url,a_token,a_key) as (proc_a,port_a), bridge(b_url,b_token,b_key) as (proc_b,port_b):
                with edge(port_a,d) as host_a, edge(port_b,d) as host_b:
                    async def go():
                        versions=set()
                        async with httpx.AsyncClient(trust_env=False,verify=trust,timeout=4) as plain:
                            for proc,port in ((proc_a,port_a),(proc_b,port_b)):
                                addr="http://127.0.0.1:%s/mcp"%port
                                for _ in range(130):
                                    self.assertIsNone(proc.poll(),"bridge failed to start")
                                    try:
                                        self.assertEqual((await plain.get(addr)).status_code,401)
                                    except httpx.ConnectError:
                                        await asyncio.sleep(.08)
                                    else:
                                        break
                                else:
                                    self.fail("bridge not listening")
                            self.assertEqual((await plain.get(host_a+"/mcp")).status_code,401)
                            self.assertEqual((await plain.get(host_a+"/mcp",headers={"Authorization":"Bearer "+b_key})).status_code,401)
                            self.assertEqual((await plain.get(host_a+"/mcp",headers={"Authorization":"Bearer "+a_token})).status_code,401)
                            ha={"Authorization":"Bearer "+a_key}
                            for deny in ("/","/api/health","/api/state","/mcp/"):
                                self.assertEqual((await plain.get(host_a+deny,headers=ha)).status_code,404)
                            self.assertEqual((await plain.get(host_a+"/mcp?arg=x",headers=ha)).status_code,400)
                            self.assertEqual((await plain.get(host_a+"/mcp",headers={**ha,"Origin":"http://localhost"})).status_code,403)
                            direct="http://127.0.0.1:%s/mcp"%port_a
                            self.assertEqual((await plain.get(direct,headers={**ha,"Host":"other.invalid"})).status_code,403)
                            self.assertEqual((await plain.get(direct,headers=[("Authorization","Bearer "+a_key),("Authorization","Bearer "+a_key)])).status_code,401)
                            self.assertEqual((await plain.get(direct+"?test=x",headers=ha)).status_code,400)
                            self.assertEqual((await plain.get(direct[:-4]+"/api/state",headers=ha)).status_code,404)
                        async with httpx.AsyncClient(trust_env=False,timeout=4) as untrusted:
                            with self.assertRaises(httpx.ConnectError):
                                await untrusted.get(host_a+"/mcp")
                        async with httpx.AsyncClient(trust_env=False,verify=trust,headers={"Authorization":"Bearer "+a_key}) as ha:
                            async with httpx.AsyncClient(trust_env=False,verify=trust,headers={"Authorization":"Bearer "+b_key}) as hb:
                                async with client(host_a+"/mcp",ha,versions) as ca, client(host_b+"/mcp",hb,versions) as cb:
                                    for session in (ca,cb):
                                        tools={x.name for x in (await session.list_tools()).tools}
                                        self.assertEqual(tools,{"theater_poll","theater_claim","theater_submit"})
                                    async def ok(c,n,args=None):
                                        out=await c.call_tool(n,args or {})
                                        self.assertFalse(out.isError)
                                        data=out.structuredContent
                                        self.assertTrue(data["ok"])
                                        return data
                                    pa,pb=await ok(ca,"theater_poll"),await ok(cb,"theater_poll")
                                    self.assertEqual([r["scene_id"] for r in pa["jobs"]],[main["scene_id"]])
                                    self.assertEqual([r["scene_id"] for r in pb["jobs"]],[branch["scene_id"]])
                                    ja,jb=(await ok(ca,"theater_claim"))["job"],(await ok(cb,"theater_claim"))["job"]
                                    for j in (ja,jb):
                                        self.assertNotIn("claim_token",j)
                                        self.assertEqual(set(j["context"]),{"script_title","scene_title","scene_setup","instruction","lines"})
                                        text=json.dumps(j,ensure_ascii=False)
                                        for value in (a_token,b_token,a_key,b_key):
                                            self.assertNotIn(value,text)
                                    self.assertNotIn("另一幕的隐私句",str(ja))
                                    self.assertNotIn("只属于开场",str(jb))
                                    self.assertTrue((await cb.call_tool("theater_submit",{"job_id":ja["job_id"],"text":"错误身份"})).isError)
                                    f.call("/api/state?scene_id="+branch["scene_id"],op=True)
                                    a={"job_id":ja["job_id"],"text":"亮灯的是甲。"}
                                    first=await ok(ca,"theater_submit",a)
                                    again=await ok(ca,"theater_submit",a)
                                    self.assertEqual(first["line_id"],again["line_id"])
                                    self.assertTrue(again["replayed"])
                                    self.assertEqual(first["scene_id"],main["scene_id"])
                                    second=await ok(cb,"theater_submit",{"job_id":jb["job_id"],"text":"泊船的是乙。"})
                                    self.assertEqual(second["scene_id"],branch["scene_id"])
                                    self.assertEqual([r["text"] for r in f.call("/api/state?scene_id="+main["scene_id"],op=True)["lines"]],["只属于开场。","亮灯的是甲。"])
                                    self.assertEqual([r["text"] for r in f.call("/api/state?scene_id="+branch["scene_id"],op=True)["lines"]],["另一幕的隐私句。","泊船的是乙。"])
                                    f.call("/api/agents/revoke",{"agent_id":alice["agent_id"]},op=True)
                                    self.assertTrue((await ca.call_tool("theater_poll",{})).isError)
                                    self.assertTrue((await cb.call_tool("theater_poll",{})).structuredContent["ok"])
                        self.assertEqual(len(versions),1)
                        print("合成 TLS MCP SDK initialize 观察版本："+next(iter(versions)),flush=True)
                    asyncio.run(asyncio.wait_for(go(),36))


if __name__ == "__main__":
    unittest.main(verbosity=2)
