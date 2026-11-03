"""Claude Code 命令行执行器：claude -p，提示词走 stdin，--output-format json 取结果和会话 id，--resume 续接。
Router 角色：用轻量模型、禁用执行类工具；Worker 角色：默认（最强）模型、完整工具。"""
import json
import shutil
import subprocess
import threading

from .base import Executor, Result, Run

LIMIT_WORDS = ("usage limit", "rate limit", "limit reached", "quota", "overloaded", "429")


class ClaudeCodeExecutor(Executor):
    def __init__(self, cwd=".", router_model="sonnet", worker_model=None, add_dirs=(), timeout=1800):
        self.cwd, self.router_model, self.worker_model = cwd, router_model, worker_model
        self.add_dirs, self.timeout = list(add_dirs), timeout

    def run(self, prompt, session=None, role="worker"):
        return self.start(prompt, session, role).wait()

    def start(self, prompt, session=None, role="worker"):
        """后台起进程；cancel 杀掉进程。claude -p 一次只吃一份输入，所以不支持中途送入（引擎会留到下一轮，用 --resume 续上）。"""
        r = _ProcRun()
        threading.Thread(target=lambda: r.finish(self._go(r, prompt, session, role)), daemon=True).start()
        return r

    def _go(self, r, prompt, session, role):
        exe = shutil.which("claude")
        if not exe:
            return Result(error="找不到 claude 命令")
        cmd = [exe, "-p", "--output-format", "json", "--permission-mode", "acceptEdits"]
        for d in self.add_dirs:
            cmd += ["--add-dir", d]
        if role == "router":
            cmd += ["--model", self.router_model, "--disallowedTools", "Bash,Edit,Write,MultiEdit,NotebookEdit,Task,WebFetch,WebSearch"]
        elif self.worker_model:
            cmd += ["--model", self.worker_model]
        if session:
            cmd += ["--resume", session]
        if r.cancelled:
            return Result(error="cancelled")
        r.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.cwd)
        try:
            out_b, err_b = r.proc.communicate(prompt.encode("utf-8"), timeout=self.timeout)
        except subprocess.TimeoutExpired:
            r.proc.kill()
            return Result(error="超时")
        if r.cancelled:
            return Result(error="cancelled")
        p = subprocess.CompletedProcess(cmd, r.proc.returncode, out_b, err_b)
        try:
            out = json.loads(p.stdout.decode("utf-8", "replace"))
        except ValueError:
            err = (p.stderr or p.stdout).decode("utf-8", "replace")[-1000:]
            return Result(error=err, limited=any(w in err.lower() for w in LIMIT_WORDS))
        text = out.get("result") or ""
        if out.get("is_error"):
            return Result(error=text, session=out.get("session_id"), limited=any(w in text.lower() for w in LIMIT_WORDS))
        return Result(text, out.get("session_id"))


class _ProcRun(Run):
    proc = None

    def cancel(self):
        super().cancel()
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
