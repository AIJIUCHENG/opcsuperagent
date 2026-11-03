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


def serve(port=8796, host="127.0.0.1"):
    from . import panel
    from .simulate import Simulation
    sim = Simulation().start()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json; charset=utf-8"):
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
            p = unquote(self.path.split("?", 1)[0])
            if p.startswith("/panel/"):
                return self._panel(p, method, raw)
            if method == "POST" and p == "/api/demo":
                return self.send(200, run_demo())
            if method != "GET":
                return self.send(405, {"error": "method not allowed"})
            if p in ("/", "/index.html"):
                with open(os.path.join(REPO, "site", "index.html"), "rb") as f:
                    return self.send(200, f.read(), "text/html; charset=utf-8")
            if p == "/panel":
                self.send_response(301); self.send_header("Location", "/panel/"); self.end_headers(); return
            if p == "/api/tree":
                return self.send(200, {"files": tree()})
            if p.startswith("/repo/"):
                rel = p[6:]
                full = os.path.abspath(os.path.join(REPO, rel))
                if visible(rel) and full.startswith(REPO + os.sep) and os.path.isfile(full):
                    with open(full, "rb") as f:
                        return self.send(200, f.read(), "text/plain; charset=utf-8")
            return self.send(404, {"error": "not found"})

        def _panel(self, p, method, raw):
            q = self.path.split("?", 1)
            code, ctype, out = panel.handle(lambda: sim.engine, p[len("/panel"):] + ("?" + q[1] if len(q) > 1 else ""), method, raw)
            return self.send(code, out, ctype)

        def do_GET(self):
            self.route("GET")

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            self.route("POST", self.rfile.read(n) if 0 < n < 2_000_000 else b"")

    srv = ThreadingHTTPServer((host, port), H)
    srv.daemon_threads = True
    print(f"设计网页：http://{host}:{port}/   （在线面板 /panel/ 由模拟流量驱动，不调模型）", flush=True)
    srv.serve_forever()
