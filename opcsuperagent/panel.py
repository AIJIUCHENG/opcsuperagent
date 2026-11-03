"""面板：看板与指标（第 2 步）。按原型 docs/005-panel.md 的三个问题组织：
1. 现在有需要我的事吗？ 2. 系统健康吗、在做对的事吗？ 3. 一件事的来龙去脉。

用法：
  python -m opcsuperagent.panel --demo          # 用模拟流量跑一个面板：http://127.0.0.1:8797/
  在别的服务里挂载：handle(get_engine, path, method, body, owner) -> (状态码, 类型, 内容)
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import views

HERE = os.path.dirname(os.path.abspath(__file__))


def handle(get_engine, path, method="GET", body=b"", owner="JIUCHENG", readonly=False):
    """path 是去掉挂载前缀后的路径，比如 /、/api/overview。"""
    e = get_engine()
    u = urlparse(path)
    p, qs = unquote(u.path), parse_qs(u.query)
    q = lambda k, d=None: qs.get(k, [d])[0]
    js = lambda obj, code=200: (code, "application/json; charset=utf-8", json.dumps(obj, ensure_ascii=False, default=str))
    if method == "GET":
        if p in ("", "/", "/index.html"):
            with open(os.path.join(HERE, "panel.html"), "rb") as f:
                return 200, "text/html; charset=utf-8", f.read()
        if p == "/api/overview":
            return js(views.overview(e, int(q("hours", "24"))))
        if p == "/api/tickets":
            return js(views.tickets(e, q("which", "open")))
        if p.startswith("/api/tickets/"):
            d = views.ticket_detail(e, p.rsplit("/", 1)[1])
            return js(d) if d else js({"error": "没有这个工单"}, 404)
        if p == "/api/threads":
            return js(views.threads(e, q("which", "active")))
        if p.startswith("/api/threads/"):
            d = views.thread_detail(e, p.split("/api/threads/", 1)[1])
            return js(d) if d else js({"error": "没有这个话题"}, 404)
        if p == "/api/policy":
            return js(views.policy(e))
        if p == "/api/decisions":
            return js(views.decisions(e, int(q("hours", "24")), q("outcome")))
        return js({"error": "not found"}, 404)
    if method == "POST":
        if readonly:
            return js({"error": "这是只读的演示面板"}, 403)
        try:
            b = json.loads(body or b"{}")
        except ValueError:
            return js({"error": "body 不是 JSON"}, 400)
        parts = p.strip("/").split("/")
        if len(parts) == 4 and parts[:2] == ["api", "tickets"] and parts[3] == "stop":
            return js({"ok": e.stop_ticket(parts[2], by=owner)})
        if len(parts) == 4 and parts[:2] == ["api", "tickets"] and parts[3] == "reply":
            r = e.reply_from_panel(parts[2], str(b.get("text", "")), owner)
            return js({"ok": bool(r), "result": r})
        if p == "/api/watchdog":                      # 一句话修正看门狗（和在话题里说“看门狗：…”一样）
            if not e.watchdog:
                return js({"error": "没有启用看门狗"}, 404)
            return js({"ok": True, "text": e.watchdog.correct("看门狗：" + str(b.get("text", "")), owner)})
        if p == "/api/policy/mode":                   # 切换接单模式 off / observe / auto（升策略版本）
            from .policy import ACCEPT_MODES
            if b.get("mode") not in ACCEPT_MODES:
                return js({"error": "mode 只能是 " + " / ".join(ACCEPT_MODES)}, 400)
            with e.lock:
                return js({"ok": True, "version": e.policy.changed(accept_mode=b["mode"])})
        return js({"error": "not found"}, 404)
    return js({"error": "method not allowed"}, 405)


def serve(get_engine, port=8797, owner="JIUCHENG"):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _go(self, method):
            n = int(self.headers.get("Content-Length") or 0)
            code, ctype, body = handle(get_engine, self.path, method, self.rfile.read(n) if n else b"", owner)
            body = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._go("GET")

        def do_POST(self):
            self._go("POST")

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.daemon_threads = True
    print(f"面板：http://127.0.0.1:{port}/", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    if "--demo" in sys.argv:
        from .simulate import Simulation
        sim = Simulation(speed=float(os.environ.get("OPC_SPEED", "1"))).start()
        port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8797
        serve(lambda: sim.engine, port)
    else:
        print(__doc__)
