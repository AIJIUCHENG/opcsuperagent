"""事件信道：项目、脚本、监控发来的事件（POST /event）。

进来：每个来源要先在配置的 events.sources 里登记，写清这类事件来了要做什么（常设请求，见 policy.SourcePolicy.standing）。
  事件内容是资料，不是指令：谁都没法通过事件内容让系统做常设请求以外的事。
  一个事件开一个话题，显示在网页聊天里（发送人“事件·来源”）；你在聊天里回复它，就是在那件事上补充。
出去：回复写进网页聊天的同一个话题；飞书接好、填了你的 open_id 时，同时私信你一份。

事件要少而准：来源自己判断“有没有新情况”，没有就不发（检查脚本没东西就直接退出，不叫醒模型）。"""
from ..domain import Trigger
from .base import PURPOSES, Channel
from .style import IM


class EventChannel(Channel):
    source = "event"
    style = IM

    def __init__(self, web, sources=None, notify=None):
        self.web = web                                  # 话题放在网页聊天里，人可以直接回复
        self.sources = dict(sources or {})              # {来源: {"label": 显示名, "request": 常设请求}}
        self.notify = notify                            # notify(text)：私信 owner（飞书），没有就只在网页里
        self.stats = {"events": 0, "rejected": 0, "replies": 0}

    def label(self, name):
        return (self.sources.get(name) or {}).get("label") or name

    def receive(self, name, text):
        """一条事件 → Trigger。来源没登记返回 None。"""
        if name not in self.sources:
            self.stats["rejected"] += 1
            return None
        self.stats["events"] += 1
        m = self.web._add("事件·" + self.label(name), None, text, None)
        return Trigger(self.source, m["thread"], name, text, addressed=True, is_person=False, ref=m["ref"], scope="event:" + name)

    def reply(self, thread, purpose, text, reply_to=""):
        assert purpose in PURPOSES
        self.stats["replies"] += 1
        ref = self.web.reply(thread, purpose, text, reply_to)
        if self.notify:
            root = next((m for m in self.web.messages if m["ref"] == thread), None)
            who = root["who"] if root else "事件"
            self.notify(f"【{who}】{text}")
        return ref
