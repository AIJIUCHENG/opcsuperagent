"""终端里的来源 + 信道，演示用。规则和飞书一样：一条新消息开一个话题；回复某条消息就属于那条消息所在的话题。"""
import itertools
import threading
import time

from ..domain import Trigger
from .base import PURPOSES, Channel
from .style import CONSOLE


class ConsoleChannel(Channel):
    def __init__(self, quiet=False, me="JIUCHENG", source="console", style=CONSOLE):
        self._ids = itertools.count(1)
        self.msg_thread = {}            # 消息引用 -> 话题键
        self.log = []
        self.lock = threading.Lock()
        self.quiet, self.me, self.source, self.style = quiet, me, source, style

    def _new_ref(self):
        return f"{self.source[0]}{next(self._ids)}"

    def say(self, text, reply_to=None, actor=None, addressed=True, is_person=True, scope=None):
        """人在终端里说一句话 → Trigger。回复某条消息就进那条消息的话题，否则开新话题。
        scope 是接收范围：默认对着 Agent 说算私聊 dm，否则算群 chat:demo（准入表按它查）。"""
        ref = self._new_ref()
        thread = self.msg_thread.get(reply_to) or ref
        self.msg_thread[ref] = thread
        self._print(actor or self.me, thread, text, reply_to)
        return Trigger(self.source, thread, actor or self.me, text, addressed, is_person, ref, scope or ("dm" if addressed else "chat:demo"))

    def reply(self, thread, purpose, text, reply_to=""):
        assert purpose in PURPOSES
        ref = self._new_ref()
        self.msg_thread[ref] = thread
        self._print(f"agent·{purpose}", thread, text, reply_to)
        return ref

    def _print(self, who, thread, text, reply_to):
        with self.lock:
            self.log.append({"who": who, "thread": thread, "text": text})
            if not self.quiet:
                text = text.replace("\n", "\n      ") if "\n" in text else text
                print(f"  {time.strftime('%H:%M:%S')} [{self.source} 话题 {thread}] {who}：{text}", flush=True)

    def said(self, purpose=None, thread=None):
        return [m for m in self.log if (purpose is None or m["who"] == f"agent·{purpose}") and (thread is None or m["thread"] == thread)]
