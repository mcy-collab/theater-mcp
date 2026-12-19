#!/usr/bin/env python3
"""人工执行一条文游接戏任务；不调用模型、不循环、不运行剧情里的指令。"""
import argparse
import getpass
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

MAX_REPLY = 1_048_576

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def base_url(value):
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        raise argparse.ArgumentTypeError("请填写有效的本机剧场地址")
    if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost"}
            or url.username is not None or url.password is not None
            or url.query or url.fragment or url.path not in ("", "/")):
        raise argparse.ArgumentTypeError("只接受 http://127.0.0.1:端口")
    host = "127.0.0.1"
    return "http://{}:{}".format(host, port or 80)

def call(base, action, token, payload=None):
    req = Request(base + "/api/agent/" + action, data=None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                  headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                           "Accept": "application/json"}, method="GET" if payload is None else "POST")
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(req, timeout=20) as response:
            raw = response.read(MAX_REPLY + 1)
    except HTTPError as exc:
        raise ValueError("剧场返回 HTTP {}：请看接入说明，不要改用别人的密钥或换单号。".format(exc.code))
    except URLError:
        raise ValueError("连不上本机剧场。请检查剧场是否运行及端口是否一致。")
    if len(raw) > MAX_REPLY:
        raise ValueError("剧场响应超过大小限制。")
    return json.loads(raw.decode("utf-8")) if raw.strip() else None

def locate_job(value):
    if isinstance(value, dict):
        if isinstance(value.get("job_id"), str) and isinstance(value.get("claim_token"), str):
            return value
        for key in ("job", "task", "claim"):
            nested = value.get(key)
            if isinstance(nested, dict) and isinstance(nested.get("job_id"), str) and isinstance(nested.get("claim_token"), str):
                return nested
    return None

def print_json(data):
    print(json.dumps(data, ensure_ascii=False, indent=2))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", type=base_url, default=os.environ.get("THEATER_BASE_URL", "http://127.0.0.1:8765"))
    subs = parser.add_subparsers(dest="action", required=True)
    subs.add_parser("poll", help="查待办状态，不领单，不返回台词")
    claim = subs.add_parser("claim", help="只尝试领取一单")
    claim.add_argument("--out", type=Path, required=True, help="领取结果的本地文件（必须不存在）")
    submit = subs.add_parser("submit", help="把单条台词交还原幕")
    submit.add_argument("--receipt", type=Path, required=True, help="claim 保存的原始领取结果")
    submit.add_argument("--text-file", type=Path, required=True, help="只含台词的 UTF-8 文本")
    arg = parser.parse_args()
    token = os.environ.get("THEATER_AGENT_TOKEN") or getpass.getpass("这只小机的接戏密钥（输入不显示）：")
    if not token or len(token) > 512 or not token.isascii() or any(c.isspace() for c in token):
        raise ValueError("接戏密钥为空或格式不对，请使用剧场发给这只小机的密钥。")
    if arg.action == "poll":
        print_json(call(arg.url, "poll", token))
        return
    if arg.action == "claim":
        fd = os.open(str(arg.out), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        original = os.fstat(fd)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                result = call(arg.url, "claim", token, {})
                if not (isinstance(result, dict) and result.get("ok") is True and
                        ("job" in result and (result["job"] is None or locate_job(result)))):
                    raise ValueError("领单响应不符合接口格式，请检查剧场版本。")
                json.dump(result, out, ensure_ascii=False, indent=2)
                out.write("\n")
        except (OSError, ValueError, TimeoutError, KeyboardInterrupt):
            try:
                current = arg.out.lstat()
                if (current.st_dev, current.st_ino) == (original.st_dev, original.st_ino):
                    arg.out.unlink()
            except OSError:
                pass
            raise
        if locate_job(result):
            print("领到一单。请只在受信环境中打开领取回执，写一条台词后提交。")
        else:
            if isinstance(result, dict) and result.get("ok") is True and result.get("job", False) is None:
                print("暂时没有待接戏单。不要编造回执或提交台词。")
            else:
                raise ValueError("领单响应不符合接口格式，请检查剧场版本。")
        return
    source = Path(arg.receipt)
    text_file = Path(arg.text_file)
    if source.stat().st_size > MAX_REPLY or text_file.stat().st_size > 64_000:
        raise ValueError("回执或台词文件过大。")
    task = locate_job(json.loads(source.read_text(encoding="utf-8")))
    if task is None:
        raise ValueError("该回执没有可提交的戏单。")
    line = text_file.read_text(encoding="utf-8").strip()
    if not line:
        raise ValueError("台词为空。")
    result = call(arg.url, "submit", token, {"job_id": task["job_id"], "claim_token": task["claim_token"], "text": line})
    print_json(result)

if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TimeoutError) as exc:
        sys.exit("失败：" + str(exc))
