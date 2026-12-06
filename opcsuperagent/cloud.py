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
from .maint import Maint
from .channels.event import EventChannel
from .channels.web import WebChannel
from .engine import Engine
from .executors.mock import MockExecutor
from .remote import Hub, RemoteExecutor, agent_api
from .policy import Rule, SourcePolicy
from .store import Store
from .toolbox import TOOLBOX_REQUEST, Toolbox
from .watchdog import Watchdog

HERE = os.path.dirname(os.path.abspath(__file__))


def build(data_dir, agent_token, owner="me", router="remote", max_workers=3, lease=30, policy=None, watchdog=None, public_url="",
          events=None, tools_dir=None):
    """policy：配置文件里的 {accept_mode, allowed, rules}；配置改了才覆盖数据库里的策略（面板上临时改的模式不会被启动冲掉）。
    events：登记的事件来源 {来源: {label, request}}，每次启动按配置来（POST /event 进来）。
    tools_dir：工具箱目录（一个工具一个文件夹）；自检结果变了，作为来源 toolbox 的事件进来。"""
    os.makedirs(data_dir, exist_ok=True)
    store = Store(os.path.join(data_dir, "opcsuperagent.db"))
    hub = Hub(agent_token, lease)
    ch = WebChannel(store, owner)
    url = public_url.rstrip("/")
    tb = Toolbox(tools_dir, store, on_change=lambda text: (t := ev.receive("toolbox", text)) and e.receive(t))
    events = dict(events or {})
    if tools_dir and os.path.isdir(tools_dir):           # 配了工具箱目录：自检结果作为事件进来（之后面板“重新读取”加的工具也算）
        events.setdefault("toolbox", {"label": "工具箱", "request": TOOLBOX_REQUEST})
    ev = EventChannel(ch, events, lambda text: (f := getattr(getattr(e, "guide", None), "feishu", None)) and f.notify_owner(
        text + (f"\n（详情、回复：{url}/）" if url else "")))
    rex = MockExecutor(think_seconds=0.5) if router == "mock" else RemoteExecutor(hub)
    e = Engine([ch, ev] if ev.sources else ch, rex, RemoteExecutor(hub), allowed={owner}, max_workers=max_workers,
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
    with e.lock:
        e.policy.sources["event"] = SourcePolicy(standing={n: v.get("request", "") for n, v in ev.sources.items()})
    e.events, e.toolbox = ev, tb
    e.maint = Maint()                                           # 维护系统：服务器文件和数据（经 root 维护助手）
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
                 watchdog=cfg.data["watchdog"], public_url=cfg.server_url(), events=cfg.data["events"]["sources"],
                 tools_dir=cfg.tools_dir())


def serve(cfg, block=True):
    """按配置启动云端服务。block=False 时返回 (server, engine)。"""
    e, ch, hub = build_from_config(cfg)
    e.toolbox.start()                                   # 工具自检：按每个工具写的频率拿样本试
    s = cfg.data["server"]
    srv = ThreadingHTTPServer((s["host"], int(s["port"])), make_handler(e, ch, hub, cfg.secrets["OPC_OWNER_TOKEN"], cfg.owner(),
                                                                       cfg.secrets.get("OPC_EVENT_TOKEN", "")))
    srv.daemon_threads = True
    print(f"云端服务：{cfg.server_url()}/  聊天 · /panel/ 面板 · /agent/ 执行端接口 · 数据 {cfg.data_dir()}", flush=True)
    if not block:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv, e
    try:
        srv.serve_forever()
    finally:
        e.close()


def make_handler(e, ch, hub, owner_token, owner="JIUCHENG", event_token=""):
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
            if p == "/event" and method == "POST":              # 事件入口：项目、脚本发事件，用事件口令（不是你的口令）
                ev = getattr(e, "events", None)
                if not (ev and ev.sources and event_token):
                    return self.js(404, {"error": "事件入口没开：在配置里登记 events.sources，并设置 OPC_EVENT_TOKEN"})
                if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + event_token):
                    return self.js(401, {"error": "事件口令不对"})
                try:
                    b = json.loads(raw or b"{}")
                except ValueError:
                    return self.js(400, {"error": "body 不是 JSON"})
                text = str(b.get("text", "")).strip()[:4000]
                if not text:
                    return self.js(400, {"error": "空事件"})
                t = ev.receive(str(b.get("source", "")), text)
                if not t:
                    return self.js(403, {"error": "这个来源没登记：先写进配置的 events.sources"})
                return self.js(200, {"ok": True, "result": e.receive(t), "thread": t.thread})
            if p.startswith("/agent/tools") and method == "POST":   # 工具网关：执行端口令；只能调登记过的工具
                if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + hub.token):
                    return self.js(401, {"error": "执行端口令不对"})
                try:
                    b = json.loads(raw or b"{}")
                except ValueError:
                    return self.js(400, {"error": "body 不是 JSON"})
                return self.js(*tools_api(e, p[len("/agent/tools"):].strip("/"), b))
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
            if p.startswith("/panel/api/tools"):
                rest = p[len("/panel/api/tools"):].strip("/")
                if method == "GET" and not rest:
                    return self.js(200, e.toolbox.view())
                if method == "POST" and rest == "reload":
                    e.toolbox.load()
                    return self.js(200, e.toolbox.view())
                if method == "POST" and rest.endswith("/check"):
                    return self.js(200, e.toolbox.check(rest[:-len("/check")], notify=False))
                return self.js(404, {"error": "not found"})
            if p.startswith("/panel/api/maint/") and getattr(e, "maint", None):
                code, obj = e.maint.api(p[len("/panel/api/maint/"):], method, raw, parse_qs(u.query), owner)
                if "__raw__" in obj:                        # 下载：原样给文件
                    from urllib.parse import quote
                    data = obj["__raw__"]
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(obj["name"] or "file"))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(data)
                    return
                return self.js(code, obj)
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


def tools_api(e, name, b):
    """执行端调工具。会改东西的工具只给“名单里的人明确派的、正在跑的工单”用（看工单的授权，不信执行端自己说）。"""
    from urllib.parse import unquote
    name = unquote(name)
    if not name:
        return 200, {"tools": e.toolbox.prompt_lines()}
    k = e.tickets.get(int(b.get("ticket") or 0)) if str(b.get("ticket") or "0").isdigit() else None
    with e.lock:
        running = bool(k and k.id in e.running)
        sp = e.policy.source(k.channel) if k else None
        by_person = bool(k and k.mandate.strength == "explicit" and k.mandate.requester not in sp.standing
                         and (not sp.allowed or k.mandate.requester in sp.allowed))
    res = e.toolbox.call(name, b.get("inputs") or {}, by=f"工单 #{k.id}" if k else "执行端", may_write=running and by_person)
    return 200, res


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
