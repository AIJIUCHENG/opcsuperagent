"""第 4 章（§4.1 全双工、§4.2 多信道）的验收标准。"""
import time
import unittest

from opcsuperagent.channels.console import ConsoleChannel
from opcsuperagent.channels.style import EMAIL, GITHUB, IM, render
from opcsuperagent.engine import Engine
from opcsuperagent.executors.base import Executor
from opcsuperagent.executors.mock import MockExecutor


def wait(e, sec=15):
    end = time.time() + sec
    time.sleep(0.05)
    while time.time() < end and not e.idle.is_set():
        time.sleep(0.05)


def until(cond, sec=5):
    end = time.time() + sec
    while time.time() < end and not cond():
        time.sleep(0.02)
    return cond()


class PlainExecutor(Executor):
    """只实现了 run() 的执行器（像只会一问一答的命令行）：不支持中途送入。"""

    def __init__(self, inner):
        self.inner = inner

    def run(self, prompt, session=None, role="worker"):
        return self.inner.run(prompt, session, role)


class FullDuplex(unittest.TestCase):
    """§4.1：执行器跑着的时候也能接新消息、能被真正叫停；引擎从不因为执行器在跑而卡住。"""

    def make(self, worker=None, work=1.2):
        ch = ConsoleChannel(quiet=True)
        e = Engine(ch, MockExecutor(think_seconds=0.1), worker or MockExecutor(work_seconds=work), allowed={"JIUCHENG"})
        return ch, e

    def test_followup_goes_into_running_execution(self):
        ch, e = self.make()
        a = ch.say("整理周报")
        e.receive(a)
        self.assertTrue(until(lambda: 1 in e.runs))
        e.receive(ch.say("加一个对比图", reply_to=a.ref))
        wait(e)
        k = e.tickets[1]
        self.assertEqual(e.stats["delivered_midrun"], 1)
        self.assertEqual(len(k.assignments), 1)                              # 没有为补充再派一轮
        self.assertIn("加一个对比图", ch.said("result")[0]["text"])          # 结果里用上了补充

    def test_receive_never_blocks(self):
        ch, e = self.make(work=2)
        a = ch.say("整理周报")
        e.receive(a)
        until(lambda: 1 in e.runs)
        t0 = time.time()
        for i in range(5):
            e.receive(ch.say(f"补充 {i}", reply_to=a.ref))
        self.assertLess(time.time() - t0, 0.2)
        e.stop_ticket(1)
        wait(e)

    def test_stop_really_cancels(self):
        ch, e = self.make(work=5)
        e.receive(ch.say("整理周报"))
        self.assertTrue(until(lambda: 1 in e.runs))
        t0 = time.time()
        self.assertTrue(e.stop_ticket(1, by="JIUCHENG"))
        wait(e)
        self.assertLess(time.time() - t0, 1.5)                               # 不用等 5 秒跑完
        k = e.tickets[1]
        self.assertEqual(k.assignments[-1].state, "cancelled")
        self.assertEqual(k.ended["outcome"], "stopped")
        self.assertEqual(ch.said("result"), [])                              # 作废的结果不发
        self.assertEqual(e.stats["cancelled"], 1)

    def test_stop_via_router_cancels(self):
        ch, e = self.make(work=5)
        e.receive(ch.say("整理周报"))
        until(lambda: 1 in e.runs)
        e.receive(ch.say("#1 算了，不用做了"))
        wait(e)
        self.assertEqual(e.tickets[1].assignments[-1].state, "cancelled")
        self.assertEqual(len(ch.said("answer")), 1)

    def test_worker_can_drop_on_midrun_message(self):
        ch, e = self.make()
        a = ch.say("整理周报")
        e.receive(a)
        until(lambda: 1 in e.runs)
        e.receive(ch.say("不用做了", reply_to=a.ref))
        wait(e)
        self.assertEqual(e.tickets[1].ended["outcome"], "dropped")
        self.assertEqual(ch.said("result"), [])

    def test_half_duplex_executor_still_works(self):
        ch, e = self.make(worker=PlainExecutor(MockExecutor(work_seconds=0.8)))
        a = ch.say("整理周报")
        e.receive(a)
        until(lambda: 1 in e.runs)
        e.receive(ch.say("加一个对比图", reply_to=a.ref))
        wait(e)
        k = e.tickets[1]
        self.assertEqual(e.stats["delivered_midrun"], 0)
        self.assertEqual(len(k.assignments), 2)                              # 留到下一轮
        self.assertIn("加一个对比图", ch.said("result")[-1]["text"])


class MultiChannel(unittest.TestCase):
    """§4.2：同一件事，IM 说一句话，GitHub / 邮件给结构化记录。"""

    def test_render_im_is_short_and_keeps_link(self):
        txt = render(IM, "result", "周报做好了，" + "很长的说明" * 40, detail="一大段过程", links=["https://x.y/pr/1"])
        self.assertLessEqual(len(txt), IM.max_chars)
        self.assertIn("https://x.y/pr/1", txt)
        self.assertNotIn("一大段过程", txt)

    def test_render_structured(self):
        g = render(GITHUB, "result", "周报做好了", detail="过程：…\n验证：…", links=["https://x.y/pr/1"], action="请审阅")
        self.assertTrue(g.startswith("**周报做好了**"))
        self.assertIn("验证：…", g)
        self.assertIn("- https://x.y/pr/1", g)
        self.assertIn("**需要你：**请审阅", g)
        m = render(EMAIL, "attention", "需要登录", detail="说明")
        self.assertNotIn("**", m)
        self.assertIn("回复这封邮件", m)
        self.assertNotIn("说明", render(GITHUB, "acknowledgement", "好，开始", detail="说明"))

    def test_each_thread_replies_in_its_own_channel_style(self):
        im = ConsoleChannel(quiet=True)
        gh = ConsoleChannel(quiet=True, source="github", style=GITHUB)
        e = Engine([im, gh], MockExecutor(think_seconds=0.1), MockExecutor(work_seconds=0.3), allowed={"JIUCHENG"})
        e.receive(im.say("看下今天的数据，顺便开个 PR"))
        e.receive(gh.say("修一下支付页的报错，提个 PR"))
        wait(e)
        r_im, r_gh = im.said("result"), gh.said("result")
        self.assertEqual((len(r_im), len(r_gh)), (1, 1))                    # 各回各的信道
        self.assertNotIn("\n", r_im[0]["text"])
        self.assertIn("https://example.com/pr/", r_im[0]["text"])
        self.assertIn("验证：", r_gh[0]["text"])                              # GitHub 带完整记录
        self.assertTrue(r_gh[0]["text"].startswith("**"))
        self.assertEqual(e.stats["replies"]["github"]["result"], 1)


if __name__ == "__main__":
    unittest.main()
