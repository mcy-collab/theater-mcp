"""Offline integration tests; both servers are test-owned loopback endpoints."""
import concurrent.futures
import contextlib
import http.client
import json
import os
import secrets
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from theater import LocalServer,Provider,Theater,VERSION

@contextlib.contextmanager
def serve(server):
    th=threading.Thread(target=server.serve_forever,daemon=True)
    th.start()
    try:
        yield
    finally:
        server.shutdown(); server.server_close(); th.join(3)

class FakeModel(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass
    def do_POST(self):
        raw=self.rfile.read(int(self.headers["Content-Length"]))
        b=json.loads(raw)
        self.server.requests.append((self.path,b,self.headers.get("Authorization")))
        if self.path=="/redirect":
            self.send_response(302);self.send_header("Location","/another-route");self.end_headers();return
        prompt=b["messages"][0]["content"]
        out=(json.dumps({"name":"虚构测试卡","bio":"史实概要：合成测试。虚构演绎设定：只用于夹具。","voice":"克制"},ensure_ascii=False)
             if "角色卡" in prompt else "把这盏灯留给下一个旅客。")
        body=json.dumps({"choices":[{"message":{"content":out}}]}).encode()
        self.send_response(200);self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)

class Integration(unittest.TestCase):
    def setUp(self):
        self.stack=contextlib.ExitStack();self.addCleanup(self.stack.close)
        self.tmp=self.stack.enter_context(tempfile.TemporaryDirectory(dir=os.environ.get("THEATER_TEST_ROOT")))
        self.fake=ThreadingHTTPServer(("127.0.0.1",0),FakeModel)
        self.fake.requests=[]
        self.test_admin=secrets.token_urlsafe(18)
        self.test_key=secrets.token_urlsafe(18)
        self.stack.enter_context(serve(self.fake))
        self.provider=Provider("http://127.0.0.1:%s/fixtures"%self.fake.server_port,"local-test-model",self.test_key)
        self.app=Theater(self.tmp,self.test_admin,self.provider)
        self.server=LocalServer(("127.0.0.1",0),self.app)
        self.stack.enter_context(serve(self.server))
        self.cookie=""
    def call(self,path,body=None,op=False,token=None,headers=None,status=200):
        h={"Content-Type":"application/json"}
        if op:
            h["Cookie"]=self.cookie
        if token:
            h["Authorization"]="Bearer "+token
        h.update(headers or {})
        c=http.client.HTTPConnection("127.0.0.1",self.server.server_port,timeout=6)
        try:
            c.request("POST" if body is not None else "GET",path,json.dumps(body,ensure_ascii=False).encode() if body is not None else None,h)
            r=c.getresponse();b=r.read()
            self.assertEqual(r.status,status,(path,b))
            if r.getheader("Set-Cookie") and path=="/api/login":
                self.cookie=r.getheader("Set-Cookie").split(";",1)[0]
            return json.loads(b) if r.getheader("Content-Type","").startswith("application/json") else b
        finally:
            c.close()
    def login(self):
        self.call("/api/login",{"key":self.test_admin})
    def setup_story(self):
        self.login()
        s=self.call("/api/scripts",{"title":"合成港口"},op=True)
        branch=self.call("/api/scenes",{"script_id":s["script_id"],"parent_id":s["scene_id"],"title":"另一条路","setup":"另一幕专用。"},op=True)
        self.call("/api/lines",{"scene_id":s["scene_id"],"speaker":"幕内旁白","text":"只属于开场。"},op=True)
        self.call("/api/lines",{"scene_id":branch["scene_id"],"speaker":"秘密场","text":"另一幕的隐私句。"},op=True)
        return s,branch
    def reg(self,name):
        return self.call("/api/agents",{"name":name},op=True)
    def test_dual_explicit_assignment_isolated_original_scene_and_replay(self):
        s,br=self.setup_story()
        a,b=self.reg("甲机"),self.reg("乙机")
        self.assertEqual(self.call("/api/agent/poll",token=a["token"])["jobs"],[])
        base={"scene_id":s["scene_id"],"agent_ids":[a["agent_id"],a["agent_id"],b["agent_id"]],
              "request_id":"dispatch_fixture_01","instruction":"短台词"}
        r=self.call("/api/dispatch",base,op=True)
        self.assertEqual(len(r["jobs"]),2)
        self.assertEqual(self.call("/api/dispatch",base,op=True)["jobs"],r["jobs"])
        self.call("/api/dispatch",{**base,"instruction":"不同要求"},op=True,status=409)
        self.call("/api/lines",{"scene_id":s["scene_id"],"speaker":"追加","text":"派单后新增，不应流入领取上下文"},op=True)
        aonly=self.call("/api/agent/poll",token=a["token"])["jobs"]
        bonly=self.call("/api/agent/poll",token=b["token"])["jobs"]
        self.assertEqual(len(aonly),1);self.assertEqual(len(bonly),1)
        aid,bid=aonly[0]["job_id"],bonly[0]["job_id"]
        self.call("/api/agent/claim",{"job_id":bid},token=a["token"],status=404)
        self.call("/api/agent/submit",{"job_id":aid,"claim_token":"bad","text":"a"},token=a["token"],status=409)
        with concurrent.futures.ThreadPoolExecutor() as pool:
            ca,cb=list(pool.map(lambda _:self.call("/api/agent/claim",{},token=a["token"])["job"],range(2)))
        self.assertEqual(ca,cb)
        self.assertEqual(ca["scene_id"],s["scene_id"])
        self.assertEqual(ca["context"]["lines"],[{"speaker":"幕内旁白","text":"只属于开场。"}])
        self.assertNotIn("令牌",json.dumps(ca["context"],ensure_ascii=False))
        self.call("/api/agent/submit",{"job_id":aid,"claim_token":ca["claim_token"],"text":"不许代交"},token=b["token"],status=404)
        self.call("/api/agent/submit",{"job_id":aid,"claim_token":"bad","text":"a"},token=a["token"],status=409)
        sub={"job_id":aid,"claim_token":ca["claim_token"],"text":"甲机回稿","scene_id":br["scene_id"]}
        x=self.call("/api/agent/submit",sub,token=a["token"])
        y=self.call("/api/agent/submit",sub,token=a["token"])
        self.assertFalse(x["replayed"]);self.assertTrue(y["replayed"]);self.assertEqual(x["line_id"],y["line_id"])
        self.call("/api/agent/submit",{**sub,"text":"重写"},token=a["token"],status=409)
        bc=self.call("/api/agent/claim",{},token=b["token"])["job"]
        self.call("/api/agent/submit",{"job_id":bid,"claim_token":bc["claim_token"],"text":"乙机回稿"},token=b["token"])
        self.assertIsNone(self.call("/api/agent/claim",{},token=a["token"])["job"])
        current=self.call("/api/state?scene_id="+s["scene_id"],op=True)
        other=self.call("/api/state?scene_id="+br["scene_id"],op=True)
        self.assertEqual([x["text"] for x in current["lines"]],["只属于开场。","派单后新增，不应流入领取上下文","甲机回稿","乙机回稿"])
        self.assertEqual([x["text"] for x in other["lines"]],["另一幕的隐私句。"])
        self.assertEqual(self.fake.requests,[])
    def test_model_both_actions_one_provider_confirm_then_return(self):
        s,br=self.setup_story()
        r=self.call("/api/roles/generate",{"scene_id":s["scene_id"],"mode":"model","seed":"保留灯"},op=True)
        self.assertEqual(r["status"],"draft")
        self.assertEqual(r["card"]["name"],"虚构测试卡")
        self.call("/api/roles/return",{"role_id":r["role_id"],"mode":"model"},op=True,status=409)
        self.assertEqual(len(self.fake.requests),1)
        entry=self.call("/api/roles/confirm",{"role_id":r["role_id"],"scene_id":br["scene_id"]},op=True)
        self.assertEqual(entry["scene_id"],s["scene_id"])
        self.assertTrue(self.call("/api/roles/confirm",{"role_id":r["role_id"]},op=True)["replayed"])
        out=self.call("/api/roles/return",{"role_id":r["role_id"],"mode":"model","scene_id":br["scene_id"]},op=True)
        self.assertEqual(out["scene_id"],s["scene_id"])
        self.assertEqual([x[0] for x in self.fake.requests],["/fixtures","/fixtures"])
        self.assertEqual([x[1]["model"] for x in self.fake.requests],["local-test-model","local-test-model"])
        for _,b,auth in self.fake.requests:
            self.assertEqual(auth,"Bearer "+self.test_key)
            self.assertNotIn("tools",b)
            self.assertNotIn("另一幕的隐私句",json.dumps(b,ensure_ascii=False))
        raw=json.dumps(self.call("/api/state?scene_id="+s["scene_id"],op=True),ensure_ascii=False)
        self.assertIn("把这盏灯留给下一个旅客。",raw)
        self.assertNotIn(self.test_key,raw)
    def test_unconfigured_demo_and_readable_status(self):
        self.app.provider=Provider()
        s,_=self.setup_story()
        self.assertFalse(self.call("/api/state",op=True)["provider_configured"])
        b={"scene_id":s["scene_id"],"seed":"测试"}
        out=self.call("/api/roles/generate",{**b,"mode":"model"},op=True,status=409)
        self.assertEqual(out["error"]["code"],"PROVIDER_UNCONFIGURED")
        d=self.call("/api/roles/generate",{**b,"mode":"demo"},op=True)
        self.assertIn("史实概要",d["card"]["bio"])
        self.assertIn("虚构演绎",d["card"]["bio"])
        self.call("/api/roles/confirm",{"role_id":d["role_id"]},op=True)
        self.call("/api/roles/return",{"role_id":d["role_id"],"mode":"demo"},op=True)
        self.assertEqual(self.fake.requests,[])
    def test_refuses_provider_redirect_and_does_not_write(self):
        self.app.provider=Provider("http://127.0.0.1:%s/redirect"%self.fake.server_port,"fixture",self.test_key)
        s,_=self.setup_story()
        out=self.call("/api/roles/generate",{"scene_id":s["scene_id"],"mode":"model"},op=True,status=502)
        self.assertEqual(out["error"]["code"],"PROVIDER_FAILED")
        self.assertEqual([x[0] for x in self.fake.requests],["/redirect"])
        self.assertEqual(self.call("/api/state",op=True)["roles"],[])
    def test_archive_import_export_no_credentials(self):
        s,br=self.setup_story();a=self.reg("不应出现在存档")
        archive=self.call("/api/export?script_id="+s["script_id"],op=True)["archive"]
        exp=json.dumps(archive,ensure_ascii=False)
        self.assertNotIn(a["token"],exp);self.assertNotIn("不应出现在存档",exp)
        self.assertEqual(archive["scenes"][1]["parent"],s["scene_id"])
        r=self.call("/api/import",{"archive":archive},op=True)
        self.assertNotEqual(r["script_id"],s["script_id"])
        d=self.call("/api/export?script_id="+r["script_id"],op=True)["archive"]
        self.assertEqual(d["scenes"][1]["parent"],r["scene_id"])
        self.assertEqual(d["scenes"][1]["lines"],archive["scenes"][1]["lines"])
        bad=dict(archive,scenes=list(reversed(archive["scenes"])))
        self.call("/api/import",{"archive":bad},op=True,status=400)
        self.assertEqual(len(self.call("/api/state",op=True)["scripts"]),2)
        text=self.call("/api/import/text",{"title":"从文字来","text":"第一句\n\n第二句"},op=True)
        self.assertEqual(len(self.call("/api/state?scene_id="+text["scene_id"],op=True)["lines"]),2)
    def test_auth_revoke_and_static(self):
        self.assertEqual(self.call("/api/health")["version"],VERSION)
        self.assertIn(b"app.js",self.call("/"))
        self.assertIn(b"role_id",self.call("/app.js"))
        self.assertIn(b"color-scheme",self.call("/style.css"))
        self.call("/api/state",status=401)
        self.call("/api/agent/poll",token="bad",status=401)
        self.call("/api/health",headers={"Host":"untrusted.test"},status=403)
        self.call("/api/login",{"key":self.test_admin},headers={"Origin":"http://not-local.test"},status=403)
        self.login();a=self.reg("续演小机")
        self.call("/api/state",token=a["token"],status=401)
        self.call("/api/agents/revoke",{"agent_id":a["agent_id"]},op=True)
        self.call("/api/agent/poll",token=a["token"],status=401)
        self.call("/api/logout",{},op=True)
        self.call("/api/state",op=True,status=401)
    def test_untagged_text_cannot_dispatch(self):
        s,_=self.setup_story();a=self.reg("岬台小机")
        self.call("/api/lines",{"scene_id":s["scene_id"],"speaker":"作者","text":"@岬台小机 请发单"},op=True)
        self.assertEqual(self.call("/api/agent/poll",token=a["token"])["jobs"],[])
        self.call("/api/dispatch",{"scene_id":s["scene_id"],"agent_ids":["岬台小机"],"request_id":"tiny-fixture-999","instruction":"x"},op=True,status=400)
        self.assertEqual(self.call("/api/agent/poll",token=a["token"])["jobs"],[])

if __name__=="__main__":
    unittest.main(verbosity=2)

