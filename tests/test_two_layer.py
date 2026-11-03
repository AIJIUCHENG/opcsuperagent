"""第一步（文章第 1、2 节 + 原型的领域模型）的验收标准。python -m unittest discover tests"""
import time
import unittest

from opcsuperagent.channels.console import ConsoleChannel
from opcsuperagent.engine import Engine
from opcsuperagent.executors.mock import MockExecutor
from opcsuperagent.router import parse_decisions


def wait(e, sec=10):
    end = time.time() + sec
    time.sleep(0.05)
    while time.time() < end and not e.idle.is_set():
        time.sleep(0.05)


class TwoLayer(unittest.TestCase):
    def setUp(self):
        self.ch = ConsoleChannel(quiet=True)
        self.e = Engine(self.ch, MockExecutor(think_seconds=0.3), MockExecutor(work_seconds=0.5), allowed={"JIUCHENG"})

    def test_two_requests_two_parallel_tickets(self):
        t0 = time.time()
        self.e.receive(self.ch.say("看今天的数据"))
        self.e.receive(self.ch.say("查3号店"))
        wait(self.e)
        self.assertEqual(self.e.stats["tickets"], 2)
        self.assertLess(time.time() - t0, 2.5)                   # 并行，不是串行
        self.assertEqual(len(self.ch.said("result")), 2)

    def test_followup_on_subscribed_thread_skips_router(self):
        a = self.ch.say("查3号店")
        self.e.receive(a)
        wait(self.e)
        rounds = self.e.stats["router_rounds"]
        self.e.receive(self.ch.say("再看下昨天的", reply_to=a.ref))
        wait(self.e)
        self.assertEqual(self.e.stats["router_rounds"], rounds)  # 没经过总管
        self.assertEqual(self.e.stats["fanout"], 1)
        self.assertEqual(self.e.stats["tickets"], 1)             # 没另开工单
        self.assertIn("再看下昨天的", self.ch.said("result", a.thread)[-1]["text"])

    def test_followup_during_eval_attaches_not_duplicates(self):
        a = self.ch.say("查3号店")
        self.e.receive(a)
        self.e.receive(self.ch.say("先看昨天的", reply_to=a.ref))  # 总管还没决定时就补充
        wait(self.e)
        self.assertEqual(self.e.stats["tickets"], 1)

    def test_progress_question_answered_from_board(self):
        self.e.receive(self.ch.say("查3号店"))
        wait(self.e)
        self.e.receive(self.ch.say("3号店那个怎么样了"))
        wait(self.e)
        self.assertEqual(self.e.stats["tickets"], 1)
        self.assertIn("3号店", self.ch.said("answer")[-1]["text"])

    def test_batching_when_router_busy(self):
        first = self.ch.say("整理选题")
        self.e.receive(first)
        end = time.time() + 3
        while time.time() < end and not self.e.threads[first.thread].evaluating:   # 等总管真的开始第一轮
            time.sleep(0.01)
        for t in ("谢谢", "查库存"):
            self.e.receive(self.ch.say(t))
        wait(self.e)
        self.assertEqual(self.e.stats["batched_triggers"], 2)
        self.assertEqual(self.e.stats["router_rounds"], 2)

    def test_workers_never_talk_directly(self):
        self.e.receive(self.ch.say("查库存"))
        wait(self.e)
        purposes = {m["who"] for m in self.ch.log if m["who"].startswith("agent")}
        self.assertTrue(purposes <= {"agent·acknowledgement", "agent·answer", "agent·result", "agent·attention"})

    def test_attention_then_person_reply_resumes(self):
        a = self.ch.say("抓热榜，要登录")
        self.e.receive(a)
        wait(self.e)
        self.assertEqual(len(self.ch.said("attention")), 1)
        self.e.receive(self.ch.say("登好了", reply_to=a.ref))
        wait(self.e)
        self.assertEqual(len(self.ch.said("result")), 1)

    def test_gate(self):
        self.e.receive(self.ch.say("帮我做点事", actor="路人"))
        self.e.receive(self.ch.say("随便聊聊", addressed=False))
        wait(self.e)
        self.assertEqual(self.e.stats["filtered"], 2)
        self.assertEqual(self.e.stats["router_rounds"], 0)

    def test_stop_by_person_is_not_resumed(self):
        a = self.ch.say("查库存")
        self.e.receive(a)
        wait(self.e)
        self.e.receive(self.ch.say("#1 算了"))
        wait(self.e)
        k = self.e.tickets[1]
        self.assertTrue(k.stopped_by_person)
        self.e.receive(self.ch.say("再查一次", reply_to=a.ref))  # 人叫停的工单不再被话题里的消息恢复
        wait(self.e)
        self.assertTrue(k.ended)

    def test_parse_decisions_tolerant(self):
        d = parse_decisions('好的```json\n{"decisions": [{"thread": "m1", "outcome": "accept", "title": "x"}, {"outcome": "rm"}]}\n```')
        self.assertEqual(len(d), 1)


if __name__ == "__main__":
    unittest.main()
