"""第 6 章（Watchdog）的验收标准：外部回路发现卡住、逐级纠正、一句话修正。"""
import json
import os
import tempfile
import time
import unittest

from opcsuperagent import views
from opcsuperagent.channels.console import ConsoleChannel
from opcsuperagent.engine import Engine
from opcsuperagent.executors.base import Executor, Result
from opcsuperagent.executors.mock import MockExecutor
from opcsuperagent.store import Store
from opcsuperagent.watchdog import Watchdog, parse_correction


def wait(e, sec=10):
    end = time.time() + sec
    time.sleep(0.05)
    while time.time() < end and not e.idle.is_set():
        time.sleep(0.05)


def until(cond, sec=6):
    end = time.time() + sec
    while time.time() < end and not cond():
        time.sleep(0.02)
    return cond()


class Fixed(Executor):
    """每次都回同一份汇报（模拟原地打转 / 连续失败）。"""

    def __init__(self, obj=None, error=None):
        self.obj, self.error = obj, error

    def run(self, prompt, session=None, role="worker"):
        time.sleep(0.05)
        return Result(json.dumps(self.obj or {}, ensure_ascii=False), "s1", self.error)


class Plain(Executor):
    def __init__(self, inner):
        self.inner = inner

    def run(self, prompt, session=None, role="worker"):
        return self.inner.run(prompt, session, role)


def make(worker, router=None, **settings):
    ch = ConsoleChannel(quiet=True)
    e = Engine(ch, router or MockExecutor(think_seconds=0.05), worker, allowed={"JIUCHENG"})
    return ch, e, Watchdog(e, dict({"run_warn_s": 0.3, "run_max_s": 0.8, "max_retries": 1}, **settings))


class LongRun(unittest.TestCase):
    def test_nudge_restart_then_escalate_then_resume(self):
        ch, e, wd = make(MockExecutor(work_seconds=100))
        a = ch.say("统计退款率")
        e.receive(a)
        self.assertTrue(until(lambda: 1 in e.runs))
        time.sleep(0.4)
        self.assertEqual([i["action"] for i in wd.check()], ["nudge"])           # 先提醒它汇报
        time.sleep(0.5)
        self.assertEqual([i["action"] for i in wd.check()], ["restart"])         # 再中断重派
        k = e.tickets[1]
        self.assertTrue(until(lambda: len(k.assignments) == 2 and 1 in e.runs))
        self.assertEqual((k.assignments[0].state, k.assignments[0].error), ("cancelled", "看门狗重启"))
        time.sleep(0.9)
        acts = wd.check()
        self.assertEqual([i["action"] for i in acts if i["action"] != "nudge"], ["escalate"])   # 重派用完：找人
        self.assertTrue(until(lambda: 1 not in e.runs))
        self.assertTrue(k.hold)
        self.assertEqual(views.ticket_row(e, k)["stage"], "person/answer")
        self.assertIn("还没结果", ch.said("attention")[-1]["text"])
        self.assertEqual(wd.check(), [])                                         # 找过人就安静
        e.reply_from_panel(1, "先只看昨天的", "JIUCHENG")                              # 人回话：接着做
        self.assertTrue(until(lambda: 1 in e.runs))
        self.assertFalse(k.hold)
        e.stop_ticket(1)
        self.assertEqual(len(views.ticket_detail(e, 1)["watchdog"]), 3)

    def test_half_duplex_skips_nudge(self):
        ch, e, wd = make(Plain(MockExecutor(work_seconds=3)))
        e.receive(ch.say("统计退款率"))
        until(lambda: 1 in e.runs)
        time.sleep(0.4)
        self.assertEqual([i["action"] for i in wd.check()], ["nudge_skipped"])
        e.stop_ticket(1)

    def test_no_retry_override_escalates_directly(self):
        ch, e, wd = make(MockExecutor(work_seconds=100))
        e.receive(ch.say("统计退款率"))
        until(lambda: 1 in e.runs)
        wd.correct("看门狗：#1 别再重试了")
        time.sleep(0.9)
        self.assertIn("escalate", [i["action"] for i in wd.check()])
        self.assertEqual(len(e.tickets[1].assignments), 1)


class Spin(unittest.TestCase):
    def test_same_reports_escalate(self):
        ch, e, wd = make(Fixed({"report": "progress", "summary": "还在查"}))
        a = ch.say("查 3 号店为什么没单")
        e.receive(a)
        wait(e)
        for t in ("再看看", "换个角度"):
            e.receive(ch.say(t, reply_to=a.ref))
            wait(e)
        self.assertEqual([i["probe"] for i in wd.check()], ["spin"])
        self.assertIn("原地打转", ch.said("attention")[-1]["text"])

    def test_consecutive_failures_escalate(self):
        ch, e, wd = make(Fixed(error="命令行崩了"), max_failures=2)
        a = ch.say("跑个数据")
        e.receive(a)
        wait(e)
        self.assertEqual(wd.check(), [])
        e.receive(ch.say("再试一次", reply_to=a.ref))
        wait(e)
        self.assertEqual([i["probe"] for i in wd.check()], ["failures"])
        self.assertTrue(e.tickets[1].hold)


class Router(unittest.TestCase):
    def test_stuck_round_is_aborted_and_retried(self):
        class Hang(Executor):
            n = 0

            def run(self, prompt, session=None, role="router"):
                Hang.n += 1
                if Hang.n == 1:
                    time.sleep(30)
                return MockExecutor(think_seconds=0).run(prompt, session, role)
        ch, e, wd = make(MockExecutor(work_seconds=0.1), router=Hang(), router_timeout_s=0.3)
        e.receive(ch.say("整理周报"))
        time.sleep(0.5)
        self.assertEqual([i["action"] for i in wd.check()], ["abort_round"])
        wait(e)
        self.assertEqual(len(e.tickets), 1)                                      # 消息没丢，第二轮开了工单
        self.assertEqual(len(ch.said("result")), 1)


class Remind(unittest.TestCase):
    def test_remind_once(self):
        ch, e, wd = make(MockExecutor(work_seconds=0.1), remind_after_s=0.2)
        e.receive(ch.say("抓热榜，要登录"))
        wait(e)
        time.sleep(0.3)
        self.assertEqual([i["action"] for i in wd.check()], ["remind"])
        self.assertEqual(wd.check(), [])
        self.assertEqual(len(ch.said("attention")), 2)


class Correction(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_correction("单次执行最长 1 小时"), {"set": {"run_max_s": 3600}, "ticket": {}})
        self.assertEqual(parse_correction("跑满 20 分钟就提醒它汇报"), {"set": {"run_warn_s": 1200}, "ticket": {}})
        self.assertEqual(parse_correction("最多重派 1 次")["set"], {"max_retries": 1})
        self.assertEqual(parse_correction("#3 别再重试了，#5 不用管")["ticket"], {3: "no_retry", 5: "ignore"})
        self.assertEqual(parse_correction("暂停")["set"], {"enabled": False})
        self.assertEqual(parse_correction("现在的设置"), {"show": True})
        self.assertIsNone(parse_correction("今天天气不错"))

    def test_from_chat_with_bounds(self):
        ch, e, wd = make(MockExecutor(work_seconds=0.1))
        e.receive(ch.say("看门狗：单次执行最长 1 小时"))
        self.assertTrue(until(lambda: ch.said("answer")))
        self.assertEqual(wd.s["run_max_s"], 3600)
        self.assertIn("单次执行最长改成 1 小时", ch.said("answer")[-1]["text"])
        self.assertEqual(e.stats["router_rounds"], 0)                            # 程序层处理，不进总管
        self.assertIn("已调整", wd.correct("看门狗：最多重派 9 次"))
        self.assertEqual(wd.s["max_retries"], 5)
        self.assertIn("没看懂", wd.correct("看门狗：随便吧"))
        e.receive(ch.say("看门狗：暂停", actor="路人"))                          # 名单外的人改不了
        wait(e)
        self.assertTrue(wd.s["enabled"])

    def test_llm_suggestion_is_validated(self):
        class LLM(Executor):
            def run(self, prompt, session=None, role="router"):
                return Result('{"set": {"run_max_s": 99999999, "rm -rf": 1}}')
        ch, e, _ = make(MockExecutor(work_seconds=0.1))
        wd = Watchdog(e, llm=LLM())
        wd.correct("看门狗：让它多跑一会儿")
        self.assertEqual(wd.s["run_max_s"], 172800)                              # 模型说了不算，程序限幅
        self.assertNotIn("rm -rf", wd.s)

    def test_settings_survive_restart(self):
        db = os.path.join(tempfile.mkdtemp(), "sa.db")
        ch = ConsoleChannel(quiet=True)
        e = Engine(ch, MockExecutor(think_seconds=0.05), MockExecutor(work_seconds=0.1), allowed={"JIUCHENG"}, store=Store(db))
        Watchdog(e).correct("看门狗：单次执行最长 2 小时")
        e.close()
        e2 = Engine(ch, MockExecutor(think_seconds=0.05), MockExecutor(work_seconds=0.1), allowed={"JIUCHENG"}, store=Store(db))
        wd2 = Watchdog(e2)
        self.assertEqual(wd2.s["run_max_s"], 7200)
        self.assertEqual(wd2.incidents[-1]["probe"], "correction")
        e2.close()


if __name__ == "__main__":
    unittest.main()
