"""维护系统（A 超级中台 · 维护）：在面板上管云服务器的文件和数据（docs/10-maint.md）。

中台自己不碰服务器：所有操作交给 root 拥有的维护助手（scripts/opc_maint.py，装成 /usr/local/sbin/opc-maint），
sudoers 只放行它一个。这里只做三件事：转发请求、慢操作放后台跑（磁盘统计、找大文件、数据库备份）、短时间缓存。

没装维护助手（比如在你电脑上本地跑）时，面板“维护”页会说明怎么装，其他功能不受影响。
测试、本机开发：设置 OPC_MAINT_CMD（如 "python3 scripts/opc_maint.py"）和 OPC_MAINT_CONFIG，不经过 sudo。"""
import json
import os
import shlex
import subprocess
import threading
import time
import uuid

HELPER = "/usr/local/sbin/opc-maint"
SLOW = {"disk": 30 * 60, "big": 30 * 60, "db_list": 5 * 60}          # 慢操作：后台跑，结果缓存这么多秒
JOBS = {"backup", "size"} | set(SLOW)
SYNC = {"roots", "ls", "read", "trash", "trash_list", "restore", "purge", "db_tables", "backups", "audit", "ping"}


class Maint:
    def __init__(self, cmd=None):
        env = os.environ.get("OPC_MAINT_CMD")
        self.cmd = cmd or (shlex.split(env) if env else ["sudo", "-n", HELPER])
        self.jobs, self.cache, self.lock = {}, {}, threading.Lock()

    def available(self):
        if self.cmd[:2] == ["sudo", "-n"] and not os.path.exists(HELPER):
            return False
        return True

    def run(self, req, raw=False, timeout=120):
        """调一次维护助手。raw=True（下载）时返回文件字节；否则返回 dict（出错时含 error）。"""
        if not self.available():
            return {"error": "服务器上还没装维护助手：重新跑一次“部署到服务器.bat”就会装上（docs/10-maint.md）", "missing": True}
        try:
            p = subprocess.run(self.cmd, input=json.dumps(req, ensure_ascii=False).encode("utf-8"), capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"error": f"维护助手 {timeout} 秒没回：操作太慢，稍后再试"}
        except OSError as ex:
            return {"error": f"调不动维护助手：{ex}"}
        if raw and p.returncode == 0:
            return p.stdout
        try:
            out = json.loads(p.stdout.decode("utf-8") or "{}")
        except ValueError:
            err = (p.stderr or p.stdout).decode("utf-8", "replace").strip()
            if "password is required" in err or "a terminal is required" in err:
                err = "sudo 没放行维护助手：检查 /etc/sudoers.d/opc-maint（重新部署会写好）"
            return {"error": "维护助手出错：" + (err[:300] or f"退出码 {p.returncode}")}
        return out

    # 后台任务
    def start(self, op, args, by):
        key = op + json.dumps(args, sort_keys=True, ensure_ascii=False)
        with self.lock:
            for jid, j in self.jobs.items():                 # 同一个操作正在跑：不重复开
                if j["key"] == key and not j["done"]:
                    return jid
            jid = uuid.uuid4().hex[:10]
            self.jobs[jid] = {"key": key, "op": op, "done": False, "started": time.time()}
            if len(self.jobs) > 200:
                for k in sorted(self.jobs, key=lambda k: self.jobs[k]["started"])[:50]:
                    if self.jobs[k]["done"]:
                        del self.jobs[k]

        def work():
            res = self.run({"op": op, "by": by, **args}, timeout=3700 if op == "backup" else 300)
            with self.lock:
                self.jobs[jid].update(done=True, result=res, ended=time.time())
                if op in SLOW and "error" not in res:
                    self.cache[key] = (time.time(), res)
        threading.Thread(target=work, daemon=True).start()
        return jid

    def cached(self, op, args):
        key = op + json.dumps(args, sort_keys=True, ensure_ascii=False)
        with self.lock:
            c = self.cache.get(key)
        return c if c and time.time() - c[0] < SLOW.get(op, 0) else None

    def api(self, rest, method, body, query, by):
        """面板接口（要口令）：
        GET  status                          助手装没装、是不是 root
        POST call   {op, ...}                快操作，直接返回
        POST job    {op, ..., fresh}         慢操作：有缓存直接给（fresh=true 重算），否则开后台任务
        GET  job/<id>
        GET  download?path=                  下载文件（raw 字节）"""
        parts = [x for x in rest.split("/") if x]
        if method == "GET" and parts == ["status"]:
            r = self.run({"op": "ping"}, timeout=15)
            return 200, {"installed": "error" not in r, "root": r.get("root", False), "error": r.get("error")}
        if method == "GET" and len(parts) == 2 and parts[0] == "job":
            with self.lock:
                j = self.jobs.get(parts[1])
            if not j:
                return 404, {"error": "没有这个任务（中台重启过的话任务会丢，重新点一次）"}
            return 200, {"done": j["done"], "op": j["op"], "result": j.get("result"), "sec": round((j.get("ended") or time.time()) - j["started"], 1)}
        if method == "GET" and parts == ["download"]:
            path = (query.get("path") or [""])[0]
            data = self.run({"op": "cat", "path": path, "by": by}, raw=True, timeout=600)
            if isinstance(data, dict):
                return 400, data
            return 200, {"__raw__": data, "name": os.path.basename(path)}
        if method != "POST" or len(parts) != 1 or parts[0] not in ("call", "job"):
            return 404, {"error": "not found"}
        try:
            b = json.loads(body or b"{}")
        except ValueError:
            return 400, {"error": "body 不是 JSON"}
        op = b.pop("op", None)
        fresh = bool(b.pop("fresh", False))
        b.pop("by", None)
        if parts[0] == "call":
            if op not in SYNC:
                return 400, {"error": f"{op} 不能直接调（慢操作走 job）" if op in JOBS else f"没有这个操作：{op}"}
            res = self.run({"op": op, "by": by, **b})
            if op in ("trash", "restore", "purge") and "error" not in res:
                with self.lock:                              # 文件动过了：磁盘、大文件的缓存作废
                    self.cache.clear()
            return 200, res
        if op not in JOBS:
            return 400, {"error": f"没有这个后台操作：{op}"}
        if op in SLOW and not fresh:
            c = self.cached(op, b)
            if c:
                return 200, {"done": True, "result": c[1], "cached_at": c[0]}
        return 200, {"done": False, "job": self.start(op, b, by)}
