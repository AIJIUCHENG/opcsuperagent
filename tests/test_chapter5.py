"""第 5 章（存算分离）的验收标准：状态进数据库、重启接着来；执行在远程执行端，掉线收回、补充和叫停照常。"""
import json
import os
import tempfile
import time
import unittest

from opcsuperagent import views
from opcsuperagent.channels.console import ConsoleChannel
from opcsuperagent.daemon import Agent
from opcsuperagent.engine import Engine
from opcsuperagent.executors.mock import MockExecutor
from opcsuperagent.remote import Hub, RemoteExecutor, agent_api
from opcsuperagent.store import RECOVERY_NOTE, Store


def wait(e, sec=15):
    end = time.time() + sec
    time.sleep(0.05)
    while time.time() < end and not e.idle.is_set():
        time.sleep(0.05)


def until(cond, sec=8):
    end = time.time() + sec
    while time.time() < end and not cond():
        time.sleep(0.02)
    return cond()


class Persistence(unittest.TestCase):
    def setUp(self):
        self.db = os.path.join(tempfile.mkdtemp(), "sa.db")

    def engine(self, ch, work=0.3):
        return Engine(ch, MockExecutor(think_seconds=0.1), MockExecutor(work_seconds=work), allowed={"JIUCHENG"}, store=Store(self.db))

    def restart(self, e, ch, work=0.3):
        e.close()
        ch2 = ConsoleChannel(quiet=True)
        ch2.msg_thread, ch2._ids = ch.msg_thread, ch._ids          # 同一个信道（真实信道的消息 id 本来就不会重复）
        return self.engine(ch2, work), ch2

    def test_state_survives_restart(self):
        ch = ConsoleChannel(quiet=True)
        e = self.engine(ch)
        a = ch.say("整理周报")
        e.receive(a)
        b = ch.say("抓热榜，要登录")
        e.receive(b)
        wait(e)
        e.policy.changed(accept_mode="auto")
        before = (views.overview(e)["flow"], len(e.tickets), e.tickets[2].stage(False))
        e2, ch2 = self.restart(e, ch)
        self.assertEqual((views.overview(e2)["flow"], len(e2.tickets), e2.tickets[2].stage(False)), before)
        self.assertEqual(e2.policy.accept_mode, "auto")
        self.assertEqual(e2.threads[a.thread].subscribers, {1: "own"})
        e2.receive(ch2.say("登好了", reply_to=b.ref))                 # 重启后照样直达原工单
        wait(e2)
        self.assertEqual(e2.tickets[2].ended["outcome"], "completed")
        n = ch2.say("新的一件事")
        e2.receive(n)
        wait(e2)
        self.assertGreater(n.id, max(e2.triggers) - 1)
        self.assertEqual(max(e2.tickets), 3)                          # 编号接着往下排
        e2.close()

    def test_interrupted_assignment_resumes_with_note(self):
        ch = ConsoleChannel(quiet=True)
        e = self.engine(ch, work=10)
        e.receive(ch.say("统计退款率"))
        self.assertTrue(until(lambda: 1 in e.runs))
        e.flush()
        e2, ch2 = self.restart(e, ch)                                 # 跑到一半“断电”
        wait(e2)
        k = e2.tickets[1]
        self.assertEqual([a.state for a in k.assignments], ["interrupted", "ended"])
        self.assertEqual(k.ended["outcome"], "completed")
        e2.close()

    def test_queued_eval_resumes(self):
        ch = ConsoleChannel(quiet=True)
        slow = Engine(ch, MockExecutor(think_seconds=5), MockExecutor(work_seconds=0.2), allowed={"JIUCHENG"}, store=Store(self.db))
        slow.receive(ch.say("先排队的一件事"))
        slow.receive(ch.say("后排队的一件事"))
        time.sleep(0.4)
        e2, ch2 = self.restart(slow, ch)
        wait(e2)
        self.assertEqual(len(e2.tickets), 2)                          # 重启前没评估完的消息不会丢
        e2.close()


class Remote(unittest.TestCase):
    def setUp(self):
        self.hub = Hub(token="t", lease=1.5)
        self.ch = ConsoleChannel(quiet=True)
        self.e = Engine(self.ch, MockExecutor(think_seconds=0.1), RemoteExecutor(self.hub), allowed={"JIUCHENG"})

    def agent(self, name, work=0.4):
        api = lambda path, payload: agent_api(self.hub, path, "POST", json.dumps(payload).encode(), "Bearer t")[1]
        return Agent("x", "t", MockExecutor(work_seconds=work), device=name, poll=0.1, opener=api)

    def test_bad_token_refused(self):
        self.assertEqual(agent_api(self.hub, "/claim", "POST", b'{"device":"x"}', "Bearer nope")[0], 401)

    def test_work_runs_on_device(self):
        ag = self.agent("JIUCHENG-pc").start()
        self.e.receive(self.ch.say("整理周报"))
        wait(self.e)
        self.assertEqual(len(self.ch.said("result")), 1)
        v = views.overview(self.e)["remote"]
        self.assertEqual(v["devices"][0]["name"], "JIUCHENG-pc")
        self.assertEqual(v["devices"][0]["done"], 1)
        ag.stopped.set()

    def test_device_reintroduces_itself_after_cloud_restart(self):
        """云端重启后（内存里的执行端名单清空了），执行端下一次认领时重新报执行器、并发、角色，面板上不会是空的。"""
        ag = self.agent("JIUCHENG-pc").start()
        self.assertEqual(self.hub.view()["devices"][0]["info"]["executor"], "MockExecutor")
        fresh = Hub(token="t", lease=1.5)                             # 重启后的云端
        ag.opener = lambda path, payload: agent_api(fresh, path, "POST", json.dumps(payload).encode(), "Bearer t")[1]
        end = time.time() + 30
        while time.time() < end and not (fresh.view()["devices"] and fresh.view()["devices"][0]["info"]):
            time.sleep(0.1)
        info = fresh.view()["devices"][0]["info"]
        self.assertEqual((info["executor"], info["slots"], info["roles"]), ("MockExecutor", 1, ["worker", "router"]))
        ag.stopped.set()

    def test_old_device_without_rehello_still_gets_work(self):
        """老版本执行端（不认“重新报信息”的信号、也没 hello 过）：只被问一次，之后照常领活。"""
        call = lambda path, payload: agent_api(self.hub, path, "POST", json.dumps({"device": "old-pc", **payload}).encode(), "Bearer t")[1]
        self.assertTrue(call("/claim", {"wait": 0})["hello"])
        self.e.receive(self.ch.say("整理周报"))
        end = time.time() + 10
        job = None
        while time.time() < end and not job:
            job = call("/claim", {"roles": ["router", "worker"], "wait": 1}).get("job")
        self.assertIsNotNone(job)

    def test_no_device_queues_then_runs(self):
        self.e.receive(self.ch.say("整理周报"))
        time.sleep(0.6)
        self.assertEqual(self.hub.view()["queued"], 1)                # 没有执行端：活在排队，不丢
        ag = self.agent("JIUCHENG-pc").start()
        wait(self.e)
        self.assertEqual(len(self.ch.said("result")), 1)
        ag.stopped.set()

    def test_midrun_followup_and_cancel_through_device(self):
        ag = self.agent("JIUCHENG-pc", work=1.2).start()
        a = self.ch.say("整理周报")
        self.e.receive(a)
        until(lambda: self.hub.view()["running"] == 1)
        self.e.receive(self.ch.say("加一个对比图", reply_to=a.ref))
        wait(self.e)
        self.assertIn("加一个对比图", self.ch.said("result")[0]["text"])
        self.assertEqual(len(self.e.tickets[1].assignments), 1)
        b = self.ch.say("统计退款率")
        self.e.receive(b)
        until(lambda: self.hub.view()["running"] == 1)
        t0 = time.time()
        self.e.stop_ticket(2)
        wait(self.e)
        self.assertLess(time.time() - t0, 1)
        self.assertEqual(self.e.tickets[2].assignments[-1].state, "cancelled")
        ag.stopped.set()

    def test_device_lost_job_moves_to_another(self):
        lost = self.agent("laptop", work=30)
        lost.hello()
        self.e.receive(self.ch.say("整理周报"))
        until(lambda: self.hub.jobs)
        import threading
        threading.Thread(target=lost.work_JIUCHENG, args=(1,), daemon=True).start()   # 认领后就“合上盖子”：不再轮询
        until(lambda: self.hub.view()["running"] == 1)
        lost.poll_every = 999
        ag = self.agent("desktop").start()
        wait(self.e, 20)
        self.assertEqual(len(self.ch.said("result")), 1)
        self.assertGreaterEqual(self.hub.stats["requeued"], 1)
        self.assertEqual(self.hub.done("laptop", 1, {"text": "迟到的结果"})["stale"], True)   # 迟到的结果作废
        ag.stopped.set()

    def test_panel_flags_no_online_device(self):
        self.hub.lease = 0.3
        self.e.receive(self.ch.say("整理周报"))
        until(lambda: self.hub.view()["queued"])
        with self.hub.lock:
            for j in self.hub.jobs.values():
                j.created -= 120
        self.assertTrue(any("执行端" in p["what"] for p in views.overview(self.e)["problems"]))


class Cloud(unittest.TestCase):
    """云端服务 + 执行端，走真实的 HTTP：口令、聊天、总管和执行器都在执行端上跑。"""

    def test_end_to_end_over_http(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        from opcsuperagent.cloud import build, make_handler
        e, ch, hub = build(tempfile.mkdtemp(), "agent-t")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(e, ch, hub, "owner-t"))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"

        def req(path, body=None, token="owner-t"):
            r = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None,
                                       {"Content-Type": "application/json", "Authorization": "Bearer " + token})
            try:
                with urllib.request.urlopen(r, timeout=10) as x:
                    return x.status, json.loads(x.read())
            except urllib.error.HTTPError as err:
                return err.code, None
        import urllib.error
        self.assertEqual(req("/chat/say", {"text": "x"}, token="agent-t")[0], 401)       # 执行端口令不能指挥系统
        self.assertEqual(req("/panel/api/overview", token="")[0], 401)
        ag = Agent(base + "/agent", "agent-t", MockExecutor(work_seconds=0.3, think_seconds=0.1), device="JIUCHENG-pc", poll=0.2).start()
        self.assertEqual(req("/chat/say", {"text": "整理周报"})[0], 200)
        self.assertTrue(until(lambda: any(m["purpose"] == "result" for m in ch.since()), 15))
        code, o = req("/panel/api/overview")
        self.assertEqual(o["remote"]["devices"][0]["done"], 2)                          # 总管一次 + 执行器一次
        ag.stopped.set()
        srv.shutdown()
        e.close()


if __name__ == "__main__":
    unittest.main()
