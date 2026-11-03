"""网页信道：一个最小的聊天页（cloud.py 提供），用来在没接飞书之前直接跟系统说话。
规则和飞书一样：一条新消息开一个话题；回复某条消息就进那条消息所在的话题。"""
import threading
import time
import uuid

from ..domain import Trigger
from .base import PURPOSES, Channel
from .style import IM


class WebChannel(Channel):
    source = "web"
    style = IM

    def __init__(self, store=None, me="JIUCHENG"):
        self.store, self.me = store, me
        self.lock = threading.Lock()
        self.messages = store.logs("chat", 2000) if store else []
        self.msg_thread = {m["ref"]: m["thread"] for m in self.messages}

    def _add(self, who, thread, text, reply_to, purpose=None):
        m = {"ref": "w" + uuid.uuid4().hex[:10], "thread": thread, "who": who, "text": text, "reply_to": reply_to,
             "purpose": purpose, "at": time.time()}
        with self.lock:
            m["thread"] = thread or m["ref"]
            self.messages.append(m)
            self.msg_thread[m["ref"]] = m["thread"]
            if len(self.messages) > 2000:
                del self.messages[:500]
        if self.store:
            self.store.write(logs=[("chat", m)])
        return m

    def say(self, text, reply_to=None, actor=None):
        m = self._add(actor or self.me, self.msg_thread.get(reply_to), text, reply_to)
        return Trigger(self.source, m["thread"], m["who"], text, True, True, m["ref"], "dm")

    def reply(self, thread, purpose, text, reply_to=""):
        assert purpose in PURPOSES
        return self._add("agent", thread, text, reply_to, purpose)["ref"]

    def since(self, at=0):
        with self.lock:
            return [m for m in self.messages if m["at"] > at]
