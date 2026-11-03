"""执行器接口：Router 和 Worker 都通过它调用模型。Claude Code、Codex、Gemini CLI、API、Mock 都是实现。

全双工（文章 §4.1）：start() 立刻返回一个 Run，执行在后台进行；
  run.deliver(text) 把新消息中途送进正在跑的执行（执行器支持时返回 True，不支持就由引擎留到下一轮）；
  run.cancel()      真正叫停（杀掉进程 / 中断循环），不是只在看板上标“已停”；
  run.wait()        取结果。
只实现了 run() 的执行器也能用：默认的 start() 在线程里跑 run()，不支持中途送入，cancel 只能等它跑完后丢弃结果。"""
import json
import re
import threading
from dataclasses import dataclass


@dataclass
class Result:
    text: str = ""
    session: str | None = None     # 可续接的会话 id
    error: str | None = None
    limited: bool = False          # 额度用完 / 限流（给“执行器池”自动切换用）

    def json(self):
        dec = json.JSONDecoder()
        for m in re.finditer(r"\{", self.text or ""):
            try:
                obj, _ = dec.raw_decode(self.text[m.start():])
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                continue
        return None


class Run:
    """一次正在进行的执行。"""

    def __init__(self):
        self.done = threading.Event()
        self.result: Result | None = None
        self.cancelled = False
        self.delivered: list[str] = []     # 中途送进去的消息

    def deliver(self, text: str) -> bool:
        return False

    def cancel(self):
        """叫停：等它的人立刻拿到 cancelled，不用等底下的进程 / 线程真的退出（那边自己收尾）。"""
        self.cancelled = True
        if not self.done.is_set():
            self.result = Result(error="cancelled")
            self.done.set()

    def finish(self, result):
        if self.done.is_set():                     # 已经被叫停了：迟到的结果丢掉
            return
        self.result = result
        self.done.set()

    def wait(self, timeout=None) -> Result | None:
        self.done.wait(timeout)
        return self.result


class Executor:
    supports_deliver = False      # 能不能把新消息送进正在跑的执行

    def run(self, prompt: str, session: str | None = None, role: str = "worker") -> Result:
        raise NotImplementedError

    def start(self, prompt: str, session: str | None = None, role: str = "worker") -> Run:
        r = Run()

        def go():
            try:
                res = self.run(prompt, session, role)
            except Exception as ex:                  # 执行器自己的异常不能把引擎带崩
                res = Result(error=f"{type(ex).__name__}: {ex}")
            r.finish(res)
        threading.Thread(target=go, daemon=True).start()
        return r
