"""第 2 步（看板与指标）的验收：数字等于它链接的列表长度；状态之间不矛盾；需要人的工单排在最前；面板的操作有效。"""
import json
import time
import unittest

from opcsuperagent import panel, views
from opcsuperagent.channels.console import ConsoleChannel
from opcsuperagent.engine import Engine
from opcsuperagent.executors.mock import MockExecutor


def wait(e, sec=10):
    end = time.time() + sec
    time.sleep(0.05)
    while time.time() < end and not e.idle.is_set():
        time.sleep(0.05)


class Panel(unittest.TestCase):
    def setUp(self):
        self.ch = ConsoleChannel(quiet=True)
        self.e = Engine(self.ch, MockExecutor(think_seconds=0.2), MockExecutor(work_seconds=0.3), allowed={"JIUCHENG"})
        for t in ("看今天的数据", "查3号店", "抓热榜，要登录", "谢谢"):
            self.e.receive(self.ch.say(t))
        self.e.receive(self.ch.say("路过", actor="路人"))
        wait(self.e)

    def test_flow_counts_add_up(self):
        o = views.overview(self.e)
        self.assertEqual(sum(o["flow"].values()), len(self.e.triggers))                    # 每条消息都有去向，且只算一次
        self.assertEqual(o["router"]["triggers"], sum(v for k, v in o["flow"].items() if k in views.OUTCOME_TEXT))
        self.assertEqual(o["flow"].get("accept", 0), o["work"]["created"])
        self.assertEqual(len(views.decisions(self.e, outcome="accept")), o["work"]["created"])

    def test_needs_lists_exactly_the_person_stages(self):
        o = views.overview(self.e)
        person = [r for r in views.tickets(self.e, "all") if r["stage"].startswith("person/")]
        self.assertEqual(len(o["needs"]), len(person))
        self.assertEqual(o["needs"][0]["stage_text"], "等你回答")

    def test_open_plus_ended_is_all(self):
        self.assertEqual(len(views.tickets(self.e, "open")) + len(views.tickets(self.e, "ended")), len(views.tickets(self.e, "all")))
        self.assertEqual(views.overview(self.e)["work"]["open"], len(views.tickets(self.e, "open")))

    def test_ticket_history_is_traceable(self):
        k = views.tickets(self.e, "all")[-1]
        d = views.ticket_detail(self.e, k["id"])
        self.assertTrue(d["origin"])                                                       # 依据哪条消息
        self.assertEqual(d["decision"]["outcome"], "accept")                               # 哪个决定开的
        self.assertTrue(d["assignments"] and d["reports"])                                 # 派工和汇报

    def test_quiet_when_healthy(self):
        self.assertEqual(views.overview(self.e)["problems"], [])

    def test_answer_from_panel_resumes_ticket(self):
        tid = views.overview(self.e)["needs"][0]["id"]
        code, _, body = panel.handle(lambda: self.e, f"/api/tickets/{tid}/reply", "POST", json.dumps({"text": "登好了"}).encode())
        self.assertEqual(code, 200)
        wait(self.e)
        self.assertEqual(views.overview(self.e)["needs"], [])
        self.assertEqual(self.e.tickets[tid].ended["outcome"], "completed")

    def test_stop_from_panel(self):
        tid = views.overview(self.e)["needs"][0]["id"]
        code, _, body = panel.handle(lambda: self.e, f"/api/tickets/{tid}/stop", "POST", b"{}")
        self.assertTrue(json.loads(body)["ok"])
        self.assertEqual(views.ticket_detail(self.e, tid)["stage_text"], "你叫停了")

    def test_readonly_panel_refuses_actions(self):
        code, _, _ = panel.handle(lambda: self.e, "/api/tickets/1/stop", "POST", b"{}", readonly=True)
        self.assertEqual(code, 403)

    def test_pages_render(self):
        for path in ("/", "/api/overview", "/api/tickets?which=all", "/api/threads?which=all", "/api/decisions"):
            self.assertEqual(panel.handle(lambda: self.e, path)[0], 200, path)


if __name__ == "__main__":
    unittest.main()
