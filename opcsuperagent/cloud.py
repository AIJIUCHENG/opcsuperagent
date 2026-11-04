"""云端服务（文章 §5 存算分离）：引擎 + 数据库 + 面板 + 网页聊天 + 执行端接口，放在服务器上常驻。
模型不在这里跑：总管和执行器的活都排进队列，由你电脑上的执行端（daemon.py）认领、用你自己的模型账号去做。

  OPC_OWNER_TOKEN=… OPC_AGENT_TOKEN=… python -m opcsuperagent.cloud --port 8790 --data ./opc-data
  浏览器打开 http://服务器:8790/        聊天（说一句话就是一个请求）
              http://服务器:8790/panel/  面板
  执行端：OPC_AGENT_TOKEN=… python -m opcsuperagent.daemon --server http://服务器:8790/agent

两个口令：OPC_OWNER_TOKEN 给你自己（聊天、面板，能指挥系统干活）；OPC_AGENT_TOKEN 给执行端（只能认领活、交结果）。
--router mock 时总管用规则模拟（不调模型，演示用）；默认 remote：总管的活也交给执行端。"""
import argparse
import hmac
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import panel, site
from .guide import Guide
from .channels.web import WebChannel
from .engine import Engine
from .executors.mock import MockExecutor
from .remote import Hub, RemoteExecutor, agent_api
from .policy import Rule, SourcePolicy
from .store import Store
from .watchdog import Watchdog

HERE = os.path.dirname(os.path.abspath(__file__))


def build(data_dir, agent_token, owner="me", router="remote", max_workers=3, lease=30, policy=None, watchdog=None, public_url=""):
    """policy：配置文件里的 {accept_mode, allowed, rules}；配置改了才覆盖数据库里的策略（面板上临时改的模式不会被启动冲掉）。"""
    os.makedirs(data_dir, exist_ok=True)
    store = Store(os.path.join(data_dir, "opcsuperagent.db"))
    hub = Hub(agent_token, lease)
    ch = WebChannel(store, owner)
    rex = MockExecutor(think_seconds=0.5) if router == "mock" else RemoteExecutor(hub)
    e = Engine(ch, rex, RemoteExecutor(hub), allowed={owner}, max_workers=max_workers,
               executor_name="remote", spill_dir=os.path.join(data_dir, "spill"), store=store)
    if policy is not None and store.get("policy_from_config") != policy:
        with e.lock:
            P = e.policy
            P.default_allowed = set(policy.get("allowed") or []) | {owner}
            P.sources["web"] = SourcePolicy(allowed=set(P.default_allowed))
            P.rules = [Rule(r["id"], r["name"], r["instruction"], r.get("enabled", True), r.get("speculative", False))
                       for r in policy.get("rules") or []]
            P.changed(accept_mode=policy.get("accept_mode", P.accept_mode))
        store.write(kv=[("policy_from_config", policy)])
    w = Watchdog(e)
    if watchdog and store.get("watchdog_from_config") != watchdog:   # 同理：配置改了才覆盖（聊天里一句话改的设置保留）
        w.s.update(watchdog)
        store.write(kv=[("watchdog_from_config", watchdog)])
    w.start()                                                   # §6：外部控制回路（一句话修正先用规则解析）
    Guide(e, hub, data_dir, owner, public_url)                  # 配置向导 + 飞书信道（运行时设置在数据目录里）
    return e, ch, hub


def build_from_config(cfg):
    s = cfg.data["server"]
    return build(cfg.data_dir(), cfg.secrets["OPC_AGENT_TOKEN"], cfg.owner(), s["router"], int(s["max_workers"]),
                 policy={"accept_mode": cfg.data["policy"]["accept_mode"], "allowed": cfg.allowed(), "rules": cfg.data["policy"]["rules"]},
                 watchdog=cfg.data["watchdog"], public_url=cfg.server_url())


def serve(cfg, block=True):
    """按配置启动云端服务。block=False 时返回 (server, engine)。"""
    e, ch, hub = build_from_config(cfg)
    s = cfg.data["server"]
    srv = ThreadingHTTPServer((s["host"], int(s["port"])), make_handler(e, ch, hub, cfg.secrets["OPC_OWNER_TOKEN"], cfg.owner()))
    srv.daemon_threads = True
    print(f"云端服务：{cfg.server_url()}/  聊天 · /panel/ 面板 · /agent/ 执行端接口 · 数据 {cfg.data_dir()}", flush=True)
    if not block:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv, e
    try:
        srv.serve_forever()
    finally:
        e.close()


def make_handler(e, ch, hub, owner_token, owner="JIUCHENG"):
    def authed(h):
        return bool(owner_token) and hmac.compare_digest(h.headers.get("Authorization", ""), "Bearer " + owner_token)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def out(self, code, ctype, body):
            body = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def js(self, code, obj):
            self.out(code, "application/json; charset=utf-8", json.dumps(obj, ensure_ascii=False, default=str))

        def route(self, method):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 2_000_000:
                return self.js(413, {"error": "太大"})
            raw = self.rfile.read(n) if n else b""
            u = urlparse(self.path)
            p = u.path
            if p == "/feishu/event" and method == "POST":      # 飞书事件回调：不要口令，用 Verification Token 校验
                f = getattr(e, "guide", None) and e.guide.feishu
                return self.js(*(f.handle_event(raw) if f else (404, {"error": "飞书信道没启用"})))
            if p.startswith("/agent/"):
                code, obj = agent_api(hub, p[len("/agent"):], method, raw, self.headers.get("Authorization", ""))
                return self.js(code, obj)
            if p in ("/", "/index.html"):
                with open(os.path.join(HERE, "chat.html"), "rb") as f:
                    return self.out(200, "text/html; charset=utf-8", f.read())
            if p in ("/panel", "/about"):                   # 相对地址：挂在 nginx 的 /opc/ 下面也能跳对
                self.send_response(301); self.send_header("Location", p[1:] + "/"); self.end_headers(); return
            if p.startswith("/about/"):                     # 说明：设计网页 + 模拟面板，只读、没有真实数据，不要口令
                code, ctype, body = site.handle(p[len("/about"):] + ("?" + u.query if u.query else ""), method, raw)
                if not isinstance(body, (bytes, str)):
                    body = json.dumps(body, ensure_ascii=False)
                return self.out(code, ctype, body)
            if p == "/panel/":                              # 页面本身不含数据，数据接口要口令
                return self.out(*panel.handle(lambda: e, "/", "GET"))
            if not authed(self):
                return self.js(401, {"error": "需要口令"})
            if p.startswith("/panel/api/guide/") and getattr(e, "guide", None):
                return self.js(*guide_api(e.guide, p[len("/panel/api/guide/"):], method, raw))
            if p.startswith("/panel/"):
                rest = p[len("/panel"):] + ("?" + u.query if u.query else "")
                return self.out(*panel.handle(lambda: e, rest, method, raw, owner))
            if p == "/chat/messages" and method == "GET":
                since = float(parse_qs(u.query).get("since", ["0"])[0] or 0)
                return self.js(200, {"messages": ch.since(since)})
            if p == "/chat/say" and method == "POST":
                b = json.loads(raw or b"{}")
                text = str(b.get("text", "")).strip()[:4000]
                if not text:
                    return self.js(400, {"error": "空消息"})
                t = ch.say(text, reply_to=b.get("reply_to") or None)
                return self.js(200, {"ok": True, "result": e.receive(t), "thread": t.thread})
            return self.js(404, {"error": "not found"})

        def do_GET(self):
            self.route("GET")

        def do_POST(self):
            self.route("POST")

    return H


def guide_api(g, rest, method, raw):
    """面板的配置向导接口（要口令）：GET <环节> · POST <环节>/apply|ask|test · GET job/<id>。"""
    try:
        b = json.loads(raw or b"{}") if method == "POST" else {}
    except ValueError:
        return 400, {"error": "body 不是 JSON"}
    parts = [x for x in rest.split("/") if x]
    if len(parts) == 2 and parts[0] == "job" and method == "GET":
        return 200, g.job(parts[1])
    if len(parts) == 1 and method == "GET":
        v = g.view(parts[0])
        return (200, v) if v else (404, {"error": "没有这个环节"})
    if len(parts) == 2 and method == "POST":
        node, act = parts
        if act == "apply":
            return 200, g.apply(node, b.get("changes") or {})
        if act == "ask":
            return 200, g.ask(node, str(b.get("text", "")).strip()[:2000], bool(b.get("reset")))
        if act == "test":
            return 200, g.test(node)
    return 404, {"error": "not found"}


def main():
    ap = argparse.ArgumentParser(description="opcsuperagent 云端服务")
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--host", default="127.0.0.1", help="默认只听本机，前面用 nginx 加 HTTPS")
    ap.add_argument("--data", default="./opc-data", help="数据库和 Spill 文件放哪")
    ap.add_argument("--router", default="remote", choices=["remote", "mock"])
    ap.add_argument("--owner", default="JIUCHENG")
    a = ap.parse_args()
    owner_token, agent_token = os.environ.get("OPC_OWNER_TOKEN", ""), os.environ.get("OPC_AGENT_TOKEN", "")
    if not owner_token or not agent_token or owner_token == agent_token:
        raise SystemExit("请设置两个不同的口令：OPC_OWNER_TOKEN（你自己用）和 OPC_AGENT_TOKEN（执行端用）")
    e, ch, hub = build(a.data, agent_token, a.owner, a.router)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(e, ch, hub, owner_token, a.owner))
    srv.daemon_threads = True
    print(f"云端服务：http://{a.host}:{a.port}/  面板 /panel/  执行端接口 /agent/  数据 {os.path.abspath(a.data)}", flush=True)
    try:
        srv.serve_forever()
    finally:
        e.close()


if __name__ == "__main__":
    main()
