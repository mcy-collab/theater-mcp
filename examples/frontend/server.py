#!/usr/bin/env python3
"""Separate local frontend example; never expose its demo sign-in to the internet."""
import argparse
import hashlib
import hmac
import http.client
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
from threading import Lock
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
LIMIT = 512 * 1024
KEY_COOKIE = "theater_example"
ID = re.compile(r"^[a-z0-9]{24}$")
REQUEST = re.compile(r"^[A-Za-z0-9_-]{12,90}$")


class Rejected(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message


def fixed_upstream(value):
    try:
        p = urlsplit(value)
        port = p.port
    except ValueError:
        raise ValueError("剧场地址格式错误") from None
    if (p.scheme != "http" or p.hostname != "127.0.0.1" or not port or p.path not in ("", "/")
            or p.username is not None or p.query or p.fragment):
        raise ValueError("示例只接受同机 http://127.0.0.1:端口")
    return port


def fixed_fields(value, keys):
    return {k: value[k] for k in keys if k in value}


class Front:
    def __init__(self, upstream, admin, operator):
        self.upstream, self.admin = upstream, admin
        self.operator = hashlib.sha256(operator.encode()).digest()
        self.upstream_cookie = None
        self.browser_session = secrets.token_urlsafe(32)
        self.lock = Lock()

    def call(self, target, body=None, cookie=None):
        c = http.client.HTTPConnection("127.0.0.1", self.upstream, timeout=8)
        headers = {"Accept": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        try:
            if body is None:
                c.request("GET", target, headers=headers)
            else:
                headers["Content-Type"] = "application/json"
                c.request("POST", target, json.dumps(body, ensure_ascii=False).encode(), headers)
            res = c.getresponse()
            data = res.read(LIMIT + 1)
            if len(data) > LIMIT:
                raise ValueError("response size")
            payload = json.loads(data)
            if not isinstance(payload, dict):
                raise ValueError("response type")
            return res.status, payload, res.getheader("Set-Cookie", "")
        except (OSError, ValueError, http.client.HTTPException):
            raise Rejected(502, "剧场不可用或响应过大；请核查进程，不要重新派同一单。") from None
        finally:
            c.close()

    def login_upstream(self):
        status, payload, header = self.call("/api/login", {"key": self.admin})
        if status != 200 or payload.get("ok") is not True or not header:
            raise Rejected(502, "后端未获剧场房主会话。请在服务端确认临时口令，不要在网页填写。")
        try:
            code = SimpleCookie(header)["theater_operator"].value
        except (KeyError, ValueError, CookieError):
            raise Rejected(502, "剧场没有返回预期的会话。") from None
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", code):
            raise Rejected(502, "剧场没有返回预期的会话。")
        self.upstream_cookie = "theater_operator=" + code

    def use(self, target, body=None):
        # The caller controls neither the destination host nor the upstream path.
        with self.lock:
            if self.upstream_cookie is None:
                self.login_upstream()
            status, payload, _ = self.call(target, body, self.upstream_cookie)
            if status == 401:
                self.upstream_cookie = None
                self.login_upstream()
                status, payload, _ = self.call(target, body, self.upstream_cookie)
        if status != 200 or payload.get("ok") is not True:
            code = payload.get("error", {})
            code = code.get("code") if isinstance(code, dict) else None
            if status in (400, 404, 409) and isinstance(code, str) and re.fullmatch(r"[A-Z_]{1,60}", code):
                raise Rejected(status, "剧场拒绝操作（" + code + "）；请检查原幕、对象或原请求号。")
            raise Rejected(502, "剧场未确认完成，请先在原幕核对。")
        return payload

    def state(self, scene):
        data = self.use("/api/state" + ("?scene_id=" + scene if scene else ""))
        allowed = {"scripts": ("id", "title"), "scenes": ("id", "title", "script", "parent"),
                   "agents": ("id", "name", "active"), "lines": ("id", "speaker", "text"),
                   "jobs": ("id", "agent", "name", "status")}
        return {key: [fixed_fields(row, fields) for row in data[key]] for key, fields in allowed.items()}

    def dispatch(self, raw):
        if set(raw) != {"scene_id", "agent_ids", "instruction", "request_id"}:
            raise Rejected(400, "只可传原幕、目标小机、接戏提示和请求号。")
        scene, agents, note, number = (raw[k] for k in ("scene_id", "agent_ids", "instruction", "request_id"))
        if (not valid_id(scene) or not isinstance(agents, list) or not 1 <= len(agents) <= 16
                or not all(valid_id(a) for a in agents) or not isinstance(note, str) or not 1 <= len(note.strip()) <= 2400
                or not isinstance(number, str) or not REQUEST.fullmatch(number)):
            raise Rejected(400, "派单字段不符合格式。")
        data = self.use("/api/dispatch", raw)
        return {"request_id": data["request_id"], "replayed": data.get("replayed", False),
                "jobs": [fixed_fields(row, ("job_id", "agent_id", "status")) for row in data["jobs"]]}


def valid_id(value):
    return isinstance(value, str) and bool(ID.fullmatch(value))


class LocalHTTP(ThreadingHTTPServer):
    daemon_threads = True


class View(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def log_message(self, *_):
        pass

    def display(self, status, raw, media="application/json; charset=utf-8", extra=None):
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; connect-src 'self'; "
                         "style-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def obj(self, status, value, extra=None):
        self.display(status, json.dumps(value, ensure_ascii=False).encode(), extra=extra)

    def read_payload(self):
        raw_len = self.headers.get("Content-Length", "")
        if self.headers.get("Transfer-Encoding") or not raw_len.isdecimal() or len(raw_len) > 6 or int(raw_len) > 25000:
            raise Rejected(413, "请求长度不合适。")
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise Rejected(415, "请使用 JSON。")
        try:
            obj = json.loads(self.rfile.read(int(raw_len)))
        except (ValueError, RecursionError):
            raise Rejected(400, "无效 JSON。") from None
        if not isinstance(obj, dict):
            raise Rejected(400, "需要 JSON 对象。")
        return obj

    def handle_view(self, post):
        try:
            port = self.server.server_port
            if self.headers.get_all("Host") != [f"127.0.0.1:{port}"]:
                raise Rejected(421, "请使用浏览器打开专用本机地址。")
            if post and self.headers.get_all("Origin") != [f"http://127.0.0.1:{port}"]:
                raise Rejected(403, "只接受这个示例前端的同源写操作。")
            p = urlsplit(self.path)
            url = p.path
            if not post and not p.query and url in ("/", "/app.js"):
                name, typ = ("index.html", "text/html; charset=utf-8") if url == "/" else ("app.js", "application/javascript; charset=utf-8")
                return self.display(200, (HERE / name).read_bytes(), typ)
            front = self.server.front
            if url == "/example/session" and post and not p.query:
                v = self.read_payload()
                key = v.get("key")
                if set(v) != {"key"} or not isinstance(key, str) or len(key) > 400 or not hmac.compare_digest(hashlib.sha256(key.encode()).digest(), front.operator):
                    raise Rejected(401, "示例前端口令不正确。")
                return self.obj(200, {"ok": True}, {"Set-Cookie":
                                KEY_COOKIE + "=" + front.browser_session + "; HttpOnly; SameSite=Strict; Path=/"})
            try:
                own = SimpleCookie(self.headers.get("Cookie", ""))[KEY_COOKIE].value
            except (KeyError, ValueError, CookieError):
                own = ""
            if not hmac.compare_digest(own.encode(), front.browser_session.encode()):
                raise Rejected(401, "请先登录这个本机演示。")
            if url == "/example/state" and not post:
                query = parse_qs(p.query, keep_blank_values=True, max_num_fields=1)
                if p.query and (set(query) != {"scene_id"} or len(query["scene_id"]) != 1 or not valid_id(query["scene_id"][0])):
                    raise Rejected(400, "幕编号不正确。")
                value = (query.get("scene_id") or [""])[0]
                return self.obj(200, {"ok": True, **front.state(value)})
            if url == "/example/dispatch" and post and not p.query:
                return self.obj(200, {"ok": True, **front.dispatch(self.read_payload())})
            raise Rejected(404, "这个演示未开放该操作。")
        except Rejected as exc:
            self.obj(exc.code, {"ok": False, "error": exc.message})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except (OSError, ValueError, KeyError, TypeError):
            self.obj(502, {"ok": False, "error": "读不到可用的剧场数据，请检查剧场版本。"})

    def do_GET(self):
        self.handle_view(False)

    def do_POST(self):
        self.handle_view(True)


def main():
    parser = argparse.ArgumentParser(description="固定路由的本机剧场前端演示")
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args()
    admin = os.environ.get("THEATER_ADMIN_KEY", "")
    operator = os.environ.get("THEATER_EXAMPLE_KEY") or secrets.token_urlsafe(20)
    if not 12 <= len(admin) <= 400 or not 12 <= len(operator) <= 400 or operator == admin:
        parser.error("请设置剧场后端口令；演示口令要独立，且至少 12 字符。")
    try:
        front = Front(fixed_upstream(os.environ.get("THEATER_EXAMPLE_UPSTREAM", "http://127.0.0.1:8765")), admin, operator)
    except ValueError as err:
        parser.error(str(err))
    with LocalHTTP(("127.0.0.1", args.port), View) as server:
        server.front = front
        print(f"示例前端：http://127.0.0.1:{server.server_port}/", flush=True)
        if not os.environ.get("THEATER_EXAMPLE_KEY"):
            print("示例专用临时口令（不是剧场房主口令）：" + operator, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
