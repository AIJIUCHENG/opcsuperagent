"""执行端（端侧 daemon）：装在你自己的电脑上，主动连云端认领工作，用本机的执行器（Claude Code 等）去做。

  python -m opcsuperagent.daemon --server https://你的域名/opcsuperagent/agent --executor claude --cwd D:\\work
  口令放环境变量 OPC_AGENT_TOKEN（不要写在命令行里）。

只出不进：daemon 主动发 HTTPS 请求，电脑不需要公网 IP、不开端口。
本机说了算：执行器、工作目录、并发数、接不接活（--pause）都是本机配置；云端没法让它跑别的程序、去别的目录。
凭据留在本机：模型账号、代码、cookie 都不上传，云端只拿到提示词和结果。"""
import argparse
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request

POLL = 2.0        # 跑的过程中多久问一次云端（补充 / 叫停），也是心跳
JOB_FIELDS = {"job", "prompt", "session", "role", "attempt"}      # 执行端只用这几项；别的字段一概不用
CONTROL_FIELDS = {"cwd", "dir", "workdir", "executor", "agent", "model", "access", "permission", "permissions",
                  "permission_mode", "tools", "allowed_tools", "add_dir", "add_dirs", "env", "command", "args"}


def log(*parts):
    """打日志不能把执行端弄崩：Windows 控制台不是 UTF-8 时，认不出的字换成转义。"""
    line = " ".join(str(p) for p in parts)
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        import sys
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        print(line.encode(enc, "backslashreplace").decode(enc, "replace"), flush=True)


def refuse_reason(job, roles):
    """本机说了算：用哪个执行器、在哪个目录、什么权限、什么模型，只由这台电脑的配置决定。
    活里带了这类字段（或者要的角色本机没开），整件拒收，不挑着执行。不认识的其他字段不拒收，但也不用（新旧版本能互通）。"""
    bad = sorted(set(job) & CONTROL_FIELDS)
    if bad:
        return "云端不能指定 " + "、".join(bad) + "：这些只由执行端本机的配置决定"
    if job.get("role", "worker") not in roles:
        return f"这台执行端没开 {job.get('role')} 角色"
    return ""


class Agent:
    def __init__(self, server, token, executor, device=None, slots=1, roles=("worker", "router"), poll=POLL, opener=None):
        self.server, self.token, self.executor = server.rstrip("/"), token, executor
        self.device = device or socket.gethostname()
        self.slots, self.roles, self.poll_every = slots, tuple(roles), poll
        self.opener = opener                    # 测试时可以换成进程内调用
        self.stopped = threading.Event()
        self.stats = {"jobs": 0, "errors": 0}
        self.tool_cmd = ""                      # 调工具箱的命令（本机的 python + 配置目录），替换提示词里的 {opc-tool}

    def call(self, path, payload, timeout=40):
        payload = {"device": self.device, **payload}
        if self.opener:
            return self.opener(path, payload)
        req = urllib.request.Request(self.server + path, json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.token})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())

    def hello(self):
        return self.call("/hello", {"executor": type(self.executor).__name__, "slots": self.slots, "roles": list(self.roles), "version": 1})

    def work_JIUCHENG(self, wait=20):
        """认领一个 Job 并做完。没有活就返回 False。"""
        r = self.call("/claim", {"roles": list(self.roles), "wait": wait})
        if r.get("hello"):                          # 云端重启后不认识我了：重新报一次执行器、并发、角色
            self.hello()
        job = r.get("job")
        if not job:
            return False
        why = refuse_reason(job, self.roles)
        if why:                                     # 拒收：交回一个错误结果，云端照常记录、看门狗照常处理
            self.stats["refused"] = self.stats.get("refused", 0) + 1
            log(time.strftime("%Y-%m-%d %H:%M:%S"), "daemon: 拒收", job.get("job"), why)
            self.call("/done", {"job": job.get("job"), "result": {"text": "", "session": None, "error": "执行端拒收：" + why, "limited": False}})
            return True
        self.stats["jobs"] += 1
        prompt = job["prompt"].replace("{opc-tool}", self.tool_cmd or "（这台执行端没配工具命令，先别用工具）")
        run = self.executor.start(prompt, job.get("session"), job.get("role", "worker"))
        while not run.done.wait(self.poll_every):
            try:
                p = self.call("/poll", {"job": job["job"]})
            except (urllib.error.URLError, OSError):
                continue                            # 网络抖一下：本机接着跑，下次再问
            for text in p.get("inbox") or []:
                if not run.deliver(text):           # 本机执行器不支持中途送入：记下来，结果交回后由云端下一轮再给
                    pass
            if p.get("cancel") or p.get("gone"):
                run.cancel()
                run.wait(10)
                return True
        res = run.result
        for i in range(5):                          # 交回结果：重试几次
            try:
                self.call("/done", {"job": job["job"], "result": {"text": res.text, "session": res.session,
                                                                   "error": res.error, "limited": res.limited}})
                break
            except (urllib.error.URLError, OSError):
                time.sleep(2 * (i + 1))
        return True

    def loop(self):
        while not self.stopped.is_set():
            try:
                self.work_JIUCHENG()
            except Exception as ex:                 # 云端暂时连不上：等一会儿再试
                self.stats["errors"] += 1
                log(time.strftime("%Y-%m-%d %H:%M:%S"), "daemon:", type(ex).__name__, str(ex)[:200])
                self.stopped.wait(5)

    def start(self):
        self.hello()
        for _ in range(self.slots):
            threading.Thread(target=self.loop, daemon=True).start()
        return self


def main():
    ap = argparse.ArgumentParser(description="opcsuperagent 执行端")
    ap.add_argument("--server", required=True, help="云端执行端接口，如 https://example.com/opcsuperagent/agent")
    ap.add_argument("--executor", default="claude", choices=["claude", "mock"])
    ap.add_argument("--cwd", default=".", help="执行器的工作目录（只在这里干活）")
    ap.add_argument("--slots", type=int, default=1, help="同时做几件事")
    ap.add_argument("--device", default=None, help="这台电脑的名字（默认主机名）")
    ap.add_argument("--roles", default="worker,router", help="接哪些活：worker 执行器、router 总管（逗号分隔）")
    a = ap.parse_args()
    token = os.environ.get("OPC_AGENT_TOKEN", "")
    if not token:
        raise SystemExit("请先设置环境变量 OPC_AGENT_TOKEN")
    if a.executor == "claude":
        from .executors.claude_code import ClaudeCodeExecutor
        ex = ClaudeCodeExecutor(cwd=os.path.abspath(a.cwd))
    else:
        from .executors.mock import MockExecutor
        ex = MockExecutor(work_seconds=(2, 6))
    ag = Agent(a.server, token, ex, a.device, a.slots, roles=[r.strip() for r in a.roles.split(",") if r.strip()]).start()
    log(f"执行端 {ag.device} 已连上 {a.server}，执行器 {a.executor}，工作目录 {os.path.abspath(a.cwd)}，并发 {a.slots}。Ctrl+C 退出。")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        ag.stopped.set()


if __name__ == "__main__":
    main()
