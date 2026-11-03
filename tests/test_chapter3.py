"""第 3 章（§3.1–§3.4）的验收标准：两级过滤、订阅、Inline & Spill 与链式召回、投机执行。"""
import os
import tempfile
import time
import unittest

from opcsuperagent.channels.console import ConsoleChannel
from opcsuperagent.context import INLINE_CHARS, recall
from opcsuperagent.domain import Report, Trigger
from opcsuperagent.engine import Engine
from opcsuperagent.executors.mock import MockExecutor
from opcsuperagent.policy import Policy, Rule, SourcePolicy, gate
from opcsuperagent.router import check_inferred_accept


def wait(e, sec=10):
    end = time.time() + sec
    time.sleep(0.05)
    while time.time() < end and not e.idle.is_set():
        time.sleep(0.05)


RULES = [Rule("ci-fix", "CI 失败先试修", "CI 机器人报【构建失败/测试失败】时后台先复现并尝试修复", speculative=True),
         Rule("bug-fix", "群里报 bug 要修", "群里有人报【报错/崩了】并明确要修时开工单")]


def make(mode="auto", spill=None, rules=RULES):
    ch = ConsoleChannel(quiet=True)
    pol = Policy(accept_mode=mode, default_allowed={"JIUCHENG"}, rules=list(rules),
                 sources={"console": SourcePolicy(allowed={"JIUCHENG"}, bots={"ci-bot"}, receive_all={"chat:demo"},
                                                  ignore_patterns=[r"收到|\+1"])})
    return ch, Engine(ch, MockExecutor(think_seconds=0.2), MockExecutor(work_seconds=0.3), policy=pol, spill_dir=spill)


class Gate(unittest.TestCase):
    """§3.1 第一级：程序层门禁，确定性、不调模型。"""

    def setUp(self):
        self.ch, self.e = make()
        self.P = self.e.policy

    def t(self, **kw):
        d = dict(source="console", thread="x", actor="JIUCHENG", text="帮我看下", addressed=True, is_person=True, scope="dm")
        d.update(kw)
        return Trigger(**d)

    def test_table(self):
        self.assertEqual(gate(self.P, self.t()), ("explicit", "listed_addressed"))
        self.assertEqual(gate(self.P, self.t(text="收到"))[0], None)
        self.assertEqual(gate(self.P, self.t(addressed=False, scope="chat:demo"))[0], "inferred")
        self.assertEqual(gate(self.P, self.t(addressed=False, scope="chat:other")), (None, "not_received"))
        self.assertEqual(gate(self.P, self.t(actor="路人", scope="chat:demo")), (None, "unlisted_addressed"))
        self.assertEqual(gate(self.P, self.t(actor="ci-bot", is_person=False, addressed=False, scope="chat:demo"))[0], "inferred")
        self.assertEqual(gate(self.P, self.t(actor="spam-bot", is_person=False))[1], "bot_not_listed")
        self.P.changed(accept_mode="off")
        self.assertEqual(gate(self.P, self.t(addressed=False, scope="chat:demo")), (None, "mode_off"))
        self.assertEqual(gate(self.P, self.t())[0], "explicit")              # off 也照常处理明确请求

    def test_filtered_never_reaches_router(self):
        self.e.receive(self.ch.say("收到"))
        self.e.receive(self.ch.say("中午吃啥", actor="路人"))
        wait(self.e)
        self.assertEqual(self.e.stats["router_rounds"], 0)
        self.assertEqual(self.e.stats["filtered"], 2)


class SlowPath(unittest.TestCase):
    """§3.1 第二级：推断候选逐条规则研判 + 程序校验。"""

    def test_check_inferred_accept(self):
        good = {"rule_assessments": [{"rule_id": "ci-fix", "matched": False}, {"rule_id": "bug-fix", "matched": True}],
                "direction": {"in_scope": True, "change_requested": True, "settled": True}, "intent_evidence": "崩了，修一下"}
        self.assertEqual(check_inferred_accept(good, RULES), (True, ("bug-fix",), ""))
        self.assertEqual(check_inferred_accept(dict(good, rule_assessments=good["rule_assessments"][1:]), RULES)[2], "rule_assessments_incomplete")
        self.assertEqual(check_inferred_accept(dict(good, direction={"in_scope": True, "change_requested": True, "settled": False}), RULES)[2], "direction_unsettled")
        self.assertEqual(check_inferred_accept(dict(good, intent_evidence=""), RULES)[2], "no_evidence")
        self.assertEqual(check_inferred_accept(good, [])[2], "no_rules")

    def test_group_chat_bug_opens_ticket_in_auto(self):
        ch, e = make("auto")
        e.receive(ch.say("后台崩了，修一下吧", addressed=False))
        wait(e)
        k = e.tickets[1]
        self.assertEqual((k.mandate.strength, k.mandate.rules, k.mandate.speculative), ("inferred", ("bug-fix",), False))
        self.assertEqual(len(ch.said("acknowledgement")), 1)

    def test_discussion_and_chitchat_are_ignored(self):
        ch, e = make("auto")
        e.receive(ch.say("这个报错要不要修？大家讨论下", addressed=False))
        e.receive(ch.say("中午吃什么", addressed=False))
        wait(e)
        self.assertEqual(e.stats["tickets"], 0)
        self.assertEqual(ch.log[-1]["who"], "JIUCHENG")                           # 一句话都没说

    def test_observe_records_would_accept(self):
        ch, e = make("observe")
        e.receive(ch.say("后台崩了，修一下吧", addressed=False))
        wait(e)
        self.assertEqual(e.stats["tickets"], 0)
        self.assertEqual(e.stats["would_accept"], 1)
        d = e.threads[ch.log[0]["thread"]].decisions[-1]
        self.assertTrue(d["would_accept"])
        self.assertEqual(d["proposal"]["rules"], ["bug-fix"])

    def test_inferred_cannot_stop(self):
        ch, e = make("auto")
        e.receive(ch.say("跑个数据"))
        wait(e)
        e.receive(ch.say("#1 算了别做了，构建失败", addressed=False, actor="ci-bot", is_person=False))
        wait(e)
        self.assertFalse(e.tickets[1].stopped_by_person)


class Subscriptions(unittest.TestCase):
    """§3.2 订阅：自己的话题 vs 只看上下文；跟随、退订、交回总管。"""

    def test_follow_context_and_unrelated(self):
        ch, e = make()
        other = ch.say("排查支付问题")
        e.receive(other)
        wait(e)
        a = ch.say("整理周报")
        e.receive(a)
        wait(e)
        k = e.tickets[2]
        e.receive(ch.say(f"关注话题 {other.thread}", reply_to=a.ref))
        wait(e)
        self.assertEqual(e.threads[other.thread].subscribers[k.id], "context")
        before = e.stats["fanout"]
        e.receive(ch.say("支付那边补充一句", reply_to=other.ref))           # 只扇出给自己的工单 #1
        wait(e)
        self.assertEqual(e.stats["fanout"], before + 1)
        self.assertNotIn(k.id, [x for x, kind in e.threads[other.thread].subscribers.items() if kind == "own"])
        e.receive(ch.say(f"退订话题 {other.thread}", reply_to=a.ref))
        wait(e)
        self.assertNotIn(k.id, e.threads[other.thread].subscribers)

    def test_handback_goes_to_router_and_opens_new_ticket(self):
        ch, e = make()
        a = ch.say("整理周报")
        e.receive(a)
        wait(e)
        e.receive(ch.say("另一件事：查下3号店退款", reply_to=a.ref))
        wait(e)
        self.assertEqual(e.stats["handback"], 1)
        self.assertEqual(e.stats["tickets"], 2)
        self.assertEqual(e.tickets[2].origin_thread, a.thread)
        d = e.threads[a.thread].decisions[-1]
        self.assertEqual((d["outcome"], d["ticket"]), ("accept", 2))


class Context(unittest.TestCase):
    """§3.3 Inline & Spill + 链式召回。"""

    def test_long_message_spills_and_chain_recall(self):
        d = tempfile.mkdtemp()
        ch, e = make(spill=d)
        long = "很长的需求说明。" * 60
        t = ch.say(long)
        e.receive(t)
        wait(e)
        line = e.spill.inline(t)
        self.assertLess(len(line), INLINE_CHARS + 120)
        self.assertIn(f"trigger-{t.id}.md", line)
        self.assertTrue(os.path.exists(os.path.join(d, f"trigger-{t.id}.md")))
        th = recall(e, f"thread:{t.thread}")
        self.assertIn("ticket:1", th["next"])
        k = recall(e, "ticket:1")
        self.assertIn(f"thread:{t.thread}", k["next"])
        txt = open(os.path.join(d, "ticket-1.md"), encoding="utf-8").read()
        self.assertIn(f"thread-{t.thread}.md", txt)                          # 文件里内联下一跳的路径


class Speculative(unittest.TestCase):
    """§3.4 投机执行：后台先做，有价值才交付，否则全程不出声。"""

    def test_ci_failure_delivered_when_valuable(self):
        ch, e = make("auto")
        e.receive(ch.say("构建失败：test_order 超时", addressed=False, actor="ci-bot", is_person=False))
        wait(e)
        k = e.tickets[1]
        self.assertTrue(k.mandate.speculative)
        self.assertEqual(ch.said("acknowledgement"), [])                     # 投机不发确认
        self.assertEqual(len(ch.said("result")), 1)
        self.assertEqual(k.ended["outcome"], "completed")

    def test_ci_failure_discarded_silently(self):
        ch, e = make("auto")
        e.receive(ch.say("测试失败：回调断言不通过，无法复现", addressed=False, actor="ci-bot", is_person=False))
        wait(e)
        self.assertEqual(e.tickets[1].ended["outcome"], "discarded")
        self.assertEqual([m for m in ch.log if m["who"].startswith("agent")], [])
        self.assertEqual(e.stats["speculative_discarded"], 1)

    def test_speculative_question_is_not_sent(self):
        ch, e = make("auto")
        e.receive(ch.say("构建失败：x", addressed=False, actor="ci-bot", is_person=False))
        wait(e)
        k = next(iter(e.tickets.values()))
        k.ended = None
        e._on_report(k, Report("waiting", "要登录", question="请登录"))
        self.assertEqual(ch.said("attention"), [])
        self.assertEqual(k.ended["outcome"], "discarded")


if __name__ == "__main__":
    unittest.main()
