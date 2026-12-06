"""工具箱：执行器干活时能用的现成工具（抖音下载、热榜、采集……），一个工具一个文件夹，慢慢攒。

  tools/抖音下载/tool.json
  {
    "title": "抖音视频解析下载",
    "desc": "给一条抖音分享链接，返回无水印视频地址",
    "when": "要看、下载、拆解某条抖音视频时",            # 总管和执行器靠这句挑工具
    "inputs": {"url": {"desc": "抖音分享链接", "required": true, "pattern": "douyin\\\\.com"}},
    "call": {"http": {"method": "POST", "url": "http://127.0.0.1:8765/parse", "json": {"url": "{url}"}}},
           # 或 {"command": ["python3", "run.py", "{url}"]}：在工具文件夹里跑，不经过 shell
    "check": {"inputs": {"url": "https://v.douyin.com/…"}, "expect": "play_addr", "every_hours": 24},
    "needs": ["youai-video"],
    "writes": false,                                      # 会改东西 / 花钱 / 对外发：只有人明确派的工单能用
    "timeout": 60
  }

工具跑在云端那台机器上（离它依赖的服务近）。执行器经网关调用（/agent/tools/…，执行端口令）：
只能调登记过的工具、只能传声明过的参数；会改东西的工具只能给“名单里的人明确派的、正在跑的工单”用。
自检：按 check 定期拿样本试跑，能用 ↔ 不能用变了就发一个事件（来源 toolbox），中台告诉你哪个坏了。"""
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

NAME_RE = re.compile(r"^[\w\-一-鿿]{1,40}$")
ENV_RE = re.compile(r"\{env:(OPC_TOOL_[A-Z0-9_]+)\}")   # 工具要的口令：只能写在 headers 里，只认 OPC_TOOL_ 开头的环境变量
OUT_MAX = 20000
TOOLBOX_REQUEST = ("工具箱里的工具自检结果变了：不能用的，说清楚是哪个工具、坏在哪一步、可能的原因和修复建议（执行端登不了服务器，"
                   "给出可以在服务器上执行的命令）；恢复的，一句话告诉我就行，不用开工单。")


class ToolError(Exception):
    pass


def _str(v, n=300):
    return str(v or "").strip()[:n]


def parse(name, d):
    """校验一份 tool.json，返回规范化的 dict；不合格抛 ToolError（说明哪里不对）。"""
    if not NAME_RE.match(name):
        raise ToolError("文件夹名只能用中文、字母、数字、- 和 _，最多 40 个字")
    if not isinstance(d, dict):
        raise ToolError("tool.json 要是一个对象")
    t = {"name": name, "title": _str(d.get("title"), 60) or name, "desc": _str(d.get("desc")), "when": _str(d.get("when")),
         "needs": [_str(x, 60) for x in d.get("needs") or [] if _str(x, 60)], "writes": d.get("writes") is True,
         "timeout": max(1, min(int(d.get("timeout") or 60), 600)), "inputs": {}}
    if not t["desc"] or not t["when"]:
        raise ToolError("要写 desc（是什么）和 when（什么时候该用）")
    for k, spec in (d.get("inputs") or {}).items():
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,30}", k):
            raise ToolError(f"参数名 {k} 只能用小写字母、数字和 _")
        spec = spec if isinstance(spec, dict) else {}
        pat = spec.get("pattern")
        if pat:
            try:
                re.compile(pat)
            except re.error as ex:
                raise ToolError(f"参数 {k} 的 pattern 写错了：{ex}") from None
        t["inputs"][k] = {"desc": _str(spec.get("desc")), "required": spec.get("required") is True, "pattern": pat or ""}
    call = d.get("call") or {}
    if "http" in call:
        h = call["http"] or {}
        u = urllib.parse.urlparse(str(h.get("url", "")))
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ToolError("call.http.url 要是 http(s) 地址")
        method = str(h.get("method", "GET")).upper()
        if method not in ("GET", "POST"):
            raise ToolError("call.http.method 只能是 GET / POST")
        if "{env:" in json.dumps([h["url"], h.get("json")], ensure_ascii=False):
            raise ToolError("口令 {env:…} 只能写在 headers 里")
        headers = {str(k): str(v) for k, v in (h.get("headers") or {}).items()}
        bad = [v for v in headers.values() if "{env:" in v and not ENV_RE.search(v)]
        if bad:
            raise ToolError("headers 里的口令只能用 {env:OPC_TOOL_名字}：工具拿不到中台自己的口令")
        t["call"] = {"http": {"url": h["url"], "method": method, "json": h.get("json"), "headers": headers}}
    elif "command" in call:
        if "{env:" in json.dumps(call["command"], ensure_ascii=False):
            raise ToolError("命令型工具不能用 {env:…}：需要口令的话，让脚本自己读 OPC_TOOL_ 开头的环境变量")
        argv = call["command"]
        if not (isinstance(argv, list) and argv and all(isinstance(x, str) for x in argv)):
            raise ToolError("call.command 要是字符串列表，如 [\"python3\", \"run.py\", \"{url}\"]")
        t["call"] = {"command": argv}
    else:
        raise ToolError("call 里要写 http 或 command")
    used = set(re.findall(r"\{([a-z][a-z0-9_]*)\}", json.dumps(t["call"], ensure_ascii=False)))
    if used - set(t["inputs"]):
        raise ToolError(f"call 里用了没声明的参数：{', '.join(sorted(used - set(t['inputs'])))}")
    ck = d.get("check")
    if ck:
        if not isinstance(ck, dict) or not (ck.get("expect") or "").strip():
            raise ToolError("check 要写 expect：输出里出现什么才算能用（文字或正则）")
        t["check"] = {"inputs": dict(ck.get("inputs") or {}), "expect": ck["expect"],
                      "every_hours": max(0.25, float(ck.get("every_hours") or 24))}
        validate(t, t["check"]["inputs"])
    return t


def validate(t, inputs):
    """只收声明过的参数；必填的要有；有 pattern 的要匹配。返回清理过的 {参数: 字符串}。"""
    inputs = inputs if isinstance(inputs, dict) else {}
    extra = set(inputs) - set(t["inputs"])
    if extra:
        raise ToolError(f"{t['name']} 没有这些参数：{', '.join(sorted(extra))}")
    out = {}
    for k, spec in t["inputs"].items():
        v = _str(inputs.get(k), 2000)
        if not v:
            if spec["required"]:
                raise ToolError(f"缺参数 {k}（{spec['desc']}）")
            continue
        if spec["pattern"] and not re.search(spec["pattern"], v):
            raise ToolError(f"参数 {k} 的格式不对（要匹配 {spec['pattern']}）")
        out[k] = v
    return out


def _fill(x, inputs, quote=None):
    """把 {参数} 换成值。JSON 里的字符串、命令行的每一项分别替换，不拼接成 shell 命令。"""
    if isinstance(x, str):
        return re.sub(r"\{([a-z][a-z0-9_]*)\}", lambda m: (quote or str)(inputs.get(m.group(1), "")), x)
    if isinstance(x, list):
        return [_fill(v, inputs, quote) for v in x]
    if isinstance(x, dict):
        return {k: _fill(v, inputs, quote) for k, v in x.items()}
    return x


def run(t, inputs, folder=""):
    """调用一次工具。返回 {ok, output, sec, error}；output 最多 OUT_MAX 字。"""
    t0 = time.time()
    try:
        inputs = validate(t, inputs)
        c = t["call"]
        if "http" in c:
            h = c["http"]
            url = _fill(h["url"], inputs, lambda v: urllib.parse.quote(v, safe=""))
            data = json.dumps(_fill(h["json"], inputs), ensure_ascii=False).encode() if h["json"] is not None else None
            headers = {"User-Agent": "opcsuperagent-toolbox",
                       **{k: ENV_RE.sub(lambda m: os.environ.get(m.group(1), ""), v) for k, v in h["headers"].items()}}
            if data is not None:
                headers["Content-Type"] = "application/json; charset=utf-8"
            req = urllib.request.Request(url, data, headers, method=h["method"])
            try:
                with urllib.request.urlopen(req, timeout=t["timeout"]) as r:
                    out, ok = r.read(OUT_MAX * 4).decode("utf-8", "replace"), True
            except urllib.error.HTTPError as ex:
                out, ok = f"HTTP {ex.code}：" + ex.read(4000).decode("utf-8", "replace"), False
        else:
            env = {"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8", "PYTHONIOENCODING": "utf-8",
                   # Windows 上没有 SYSTEMROOT 等，子进程（如 Python 3.10）连随机数都初始化不了；这几个不是口令
                   **{k: os.environ[k] for k in ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP") if k in os.environ},
                   **{k: v for k, v in os.environ.items() if k.startswith("OPC_TOOL_")}}    # 中台自己的口令不给工具
            p = subprocess.run(_fill(c["command"], inputs), cwd=folder or None, capture_output=True, timeout=t["timeout"], env=env)
            out = p.stdout.decode("utf-8", "replace") + (("\n[stderr] " + p.stderr.decode("utf-8", "replace")[-2000:]) if p.returncode else "")
            ok = p.returncode == 0
        return {"ok": ok, "output": out[:OUT_MAX], "sec": round(time.time() - t0, 2), "error": "" if ok else out[:300]}
    except ToolError as ex:
        return {"ok": False, "output": "", "sec": 0, "error": str(ex)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": "", "sec": round(time.time() - t0, 2), "error": f"超时（{t['timeout']} 秒）"}
    except Exception as ex:                              # noqa: BLE001  网络不通、命令不存在……都算这次没成
        return {"ok": False, "output": "", "sec": round(time.time() - t0, 2), "error": f"{type(ex).__name__}：{ex}"[:300]}


def works(t, res):
    """自检：调用成功，并且输出里有 expect（先当正则，写错了就当普通文字）。"""
    if not res["ok"]:
        return False, res["error"] or "调用失败"
    exp = t["check"]["expect"]
    try:
        hit = re.search(exp, res["output"])
    except re.error:
        hit = exp in res["output"]
    return (True, "") if hit else (False, f"输出里没有“{exp}”：{res['output'][:200]}")


class Toolbox:
    def __init__(self, dir, store=None, on_change=None):
        self.dir, self.store, self.on_change = dir, store, on_change   # on_change(text)：自检结果变了（发事件）
        self.lock = threading.Lock()
        self.tools, self.errors = {}, {}
        self.state = (store.get("toolbox_state") if store else None) or {}   # {工具: {checked, ok, msg, sec, calls, last_call}}
        self.load()

    def load(self):
        tools, errors = {}, {}
        if self.dir and os.path.isdir(self.dir):
            for name in sorted(os.listdir(self.dir)):
                f = os.path.join(self.dir, name, "tool.json")
                if not os.path.isfile(f):
                    continue
                try:
                    with open(f, encoding="utf-8") as fh:
                        tools[name] = parse(name, json.load(fh))
                except (ToolError, ValueError, OSError) as ex:
                    errors[name] = str(ex)
        with self.lock:
            self.tools, self.errors = tools, errors

    def _save(self):
        if self.store:
            self.store.write(kv=[("toolbox_state", self.state)])

    def call(self, name, inputs, by="", may_write=False):
        t = self.tools.get(name)
        if not t:
            return {"ok": False, "error": f"没有这个工具：{name}（可用：{', '.join(self.tools) or '无'}）"}
        if t["writes"] and not may_write:
            return {"ok": False, "error": f"{name} 会改东西，只有名单里的人明确派的、正在跑的工单能用；需要的话先在原话题里问人"}
        res = run(t, inputs, os.path.join(self.dir, name))
        with self.lock:
            s = self.state.setdefault(name, {})
            s["calls"] = s.get("calls", 0) + 1
            s["last_call"] = {"at": time.time(), "by": by, "ok": res["ok"], "sec": res["sec"], "error": res["error"]}
        self._save()
        return res

    def check(self, name, notify=True):
        """拿样本试一次。能用 ↔ 不能用变了才通知。"""
        t = self.tools.get(name)
        if not t or "check" not in t:
            return {"ok": False, "msg": "这个工具没写自检样本"}
        res = run(t, t["check"]["inputs"], os.path.join(self.dir, name))
        ok, msg = works(t, res)
        with self.lock:
            s = self.state.setdefault(name, {})
            before = s.get("ok")
            s.update(checked=time.time(), ok=ok, msg=msg, sec=res["sec"])
        self._save()
        changed = before != ok if before is not None else not ok        # 第一次试就失败也要说
        if notify and self.on_change and changed:
            self.on_change(f"工具「{t['title']}」（{name}）" + ("自检恢复了，现在能用。" if ok else f"自检失败，现在用不了。\n原因：{msg}\n依赖：{', '.join(t['needs']) or '没写'}"))
        return {"ok": ok, "msg": msg, "sec": res["sec"], "output": res["output"][:2000]}

    def due(self, now=None):
        now = now or time.time()
        return [n for n, t in self.tools.items() if "check" in t
                and now - (self.state.get(n) or {}).get("checked", 0) >= t["check"]["every_hours"] * 3600]

    def start(self, every=60):
        def loop():
            while True:
                for n in self.due():
                    self.check(n)
                time.sleep(every)
        threading.Thread(target=loop, daemon=True).start()
        return self

    # ---- 给提示词和面板
    def prompt_lines(self):
        out = []
        for n, t in self.tools.items():
            s = self.state.get(n) or {}
            ps = ", ".join(f"--{k}{'（必填）' if v['required'] else ''} {v['desc']}" for k, v in t["inputs"].items()) or "无参数"
            flag = "" if s.get("ok") is not False else "【自检没通过，可能用不了】"
            out.append(f"- {n}：{t['desc']}。什么时候用：{t['when']}。参数：{ps}{'。会改东西，只能用在人明确派的工单上' if t['writes'] else ''}{flag}")
        return out

    def view(self):
        with self.lock:
            return {"dir": self.dir, "errors": dict(self.errors),
                    "tools": [{**{k: t[k] for k in ("name", "title", "desc", "when", "inputs", "needs", "writes")},
                               "kind": next(iter(t["call"])), "check": t.get("check"), "state": self.state.get(n) or {}}
                              for n, t in self.tools.items()]}
