"""设计网页（site/index.html）的本地服务：python -m opcsuperagent site → http://127.0.0.1:8796/
网页里的“在线演示”“在线面板”“代码”三块要这个服务配合：跑一遍演示、模拟流量的面板、浏览仓库里的文件。只读，不需要配置，不调模型。"""
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEXT = {".md", ".py", ".txt", ".json", ".yml", ".yaml", ".toml", ".sh", ".html", ".css", ".js", ".bat", ".cfg"}


def visible(rel):
    rel = rel.replace("\\", "/")
    parts = rel.split("/")
    if any(p.startswith(".") and p not in (".gitignore", ".github") for p in parts) or "__pycache__" in rel:
        return False
    if parts[0] in ("opc-config", "opc-data") or rel.endswith("secrets.env"):
        return False
    return os.path.splitext(rel)[1] in TEXT or os.path.basename(rel) in ("LICENSE", ".gitignore")


def tree():
    out = []
    for root, dirs, files in os.walk(REPO):
        dirs[:] = sorted(d for d in dirs if (not d.startswith(".") or d == ".github") and d not in ("__pycache__", "opc-config", "opc-data"))
        for f in sorted(files):
            rel = os.path.relpath(os.path.join(root, f), REPO).replace("\\", "/")
            if visible(rel):
                out.append(rel)
    top = [x for x in out if "/" not in x]
    return sorted(top, key=lambda x: (x != "README.md", x)) + [x for x in out if "/" in x]


_demo = {"lock": threading.Lock(), "at": 0, "res": None}


def run_demo():
    with _demo["lock"]:
        if _demo["at"] > time.time() - 20:
            return _demo["res"]
        t0 = time.time()
        p = subprocess.run([sys.executable, "-m", "opcsuperagent.demo"], cwd=REPO, capture_output=True, timeout=120,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        lines = (p.stdout or b"").decode("utf-8", "replace").strip().splitlines() or (p.stderr or b"").decode("utf-8", "replace").splitlines()
        _demo.update(at=time.time(), res={"ok": p.returncode == 0, "seconds": round(time.time() - t0, 1), "lines": lines})
        return _demo["res"]


_sim = {"lock": threading.Lock(), "sim": None}


def sim_engine():
    """模拟流量的引擎：第一次有人打开模拟面板时才启动。"""
    with _sim["lock"]:
        if _sim["sim"] is None:
            from .simulate import Simulation
            _sim["sim"] = Simulation().start()
    return _sim["sim"].engine


def handle(path, method="GET", raw=b""):
    """设计网页的全部请求。path 不含前缀（云端挂在 /about/ 下，本地 site 命令挂在 / 下）。返回 (状态码, 类型, 内容)。"""
    from . import panel
    p, _, query = path.partition("?")
    p = unquote(p)
    if p.startswith("/panel/"):
        return panel.handle(sim_engine, p[len("/panel"):] + ("?" + query if query else ""), method, raw)
    if method == "POST" and p == "/api/demo":
        return 200, JSON, run_demo()
    if method != "GET":
        return 405, JSON, {"error": "method not allowed"}
    if p in ("/", "/index.html"):
        with open(os.path.join(REPO, "site", "index.html"), "rb") as f:
            return 200, "text/html; charset=utf-8", f.read()
    if p == "/api/tree":
        return 200, JSON, {"files": tree()}
    if p.startswith("/repo/"):
        rel = p[6:]
        full = os.path.abspath(os.path.join(REPO, rel))
        if visible(rel) and full.startswith(REPO + os.sep) and os.path.isfile(full):
            with open(full, "rb") as f:
                return 200, "text/plain; charset=utf-8", f.read()
    return 404, JSON, {"error": "not found"}


JSON = "application/json; charset=utf-8"


def serve(port=8796, host="127.0.0.1"):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, ctype, body):
            if not isinstance(body, (bytes, str)):
                body = json.dumps(body, ensure_ascii=False)
            body = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def route(self, method, raw=b""):
            path = self.path
            if path.startswith("/about/"):              # 和云端一样的地址也能用
                path = path[len("/about"):]
            if path.split("?", 1)[0] in ("/panel", "/about"):
                self.send_response(301); self.send_header("Location", path.split("?", 1)[0].rsplit("/", 1)[-1] + "/"); self.end_headers(); return
            self.send(*handle(path, method, raw))

        def do_GET(self):
            self.route("GET")

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            self.route("POST", self.rfile.read(n) if 0 < n < 2_000_000 else b"")

    sim_engine()
    srv = ThreadingHTTPServer((host, port), H)
    srv.daemon_threads = True
    print(f"设计网页：http://{host}:{port}/   （在线面板 /panel/ 由模拟流量驱动，不调模型）", flush=True)
    srv.serve_forever()
