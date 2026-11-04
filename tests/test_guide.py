"""配置向导 + 飞书信道：点环节看现状、表单改、AI 提改动单（确认才生效）；飞书事件进来、回复回到原消息。"""
import json
import os
import stat
import tempfile
import time
import unittest
import urllib.error
import urllib.request

from opcsuperagent.cloud import build, make_handler
from opcsuperagent.channels.feishu import FeishuChannel
from opcsuperagent.daemon import Agent
from opcsuperagent.executors.base import Executor, Result, Run
from opcsuperagent.executors.mock import MockExecutor
from opcsuperagent.remote import agent_api

OWNER_OID = "ou_owner_000011112222"


class FakeFeishu:
    """假的飞书开放平台：记下发出去的回复。"""

    def __init__(self):
        self.calls = []

    def __call__(self, url, payload, token):
        self.calls.append((url, payload, token))
        if url.endswith("/tenant_access_token/internal"):
            ok = payload["app_secret"] == "sec-right"
            return {"code": 0, "tenant_access_token": "t-123", "expire": 7200} if ok else {"code": 10014, "msg": "app secret invalid"}
        if url.endswith("/bot/v3/info"):
            return {"code": 0, "bot": {"open_id": "ou_bot", "app_name": "opc 机器人"}}
        return {"code": 0, "data": {"message_id": "om_reply"}}

    def replies(self):
        return [(u.split("/messages/")[1].split("/")[0], json.loads(p["content"])["text"]) for u, p, _ in self.calls if u.endswith("/reply")]


def event(text, mid="om_1", root=None, chat="p2p", sender=OWNER_OID, mentions=(), eid=None, token="vt-1"):
    return json.dumps({"schema": "2.0", "header": {"event_id": eid or "ev-" + mid, "event_type": "im.message.receive_v1", "token": token},
                       "event": {"sender": {"sender_id": {"open_id": sender}, "sender_type": "user"},
                                 "message": {"message_id": mid, "root_id": root or "", "chat_id": "oc_1", "chat_type": chat,
                                             "message_type": "text", "content": json.dumps({"text": text}), "mentions": list(mentions)}}}).encode()


def wait(cond, sec=15):
    end = time.time() + sec
    while time.time() < end and not cond():
        time.sleep(0.05)
    return cond()


class Feishu(unittest.TestCase):
    def setUp(self):
        self.fake = FakeFeishu()
        self.f = FeishuChannel("cli_1", "sec-right", "vt-1", OWNER_OID, "JIUCHENG", post=self.fake)
        self.got = []
        self.f.on_trigger = self.got.append

    def test_url_verification_and_token(self):
        self.assertEqual(self.f.handle_event(json.dumps({"type": "url_verification", "challenge": "abc", "token": "vt-1"}).encode()),
                         (200, {"challenge": "abc"}))
        self.assertEqual(self.f.handle_event(json.dumps({"type": "url_verification", "challenge": "abc", "token": "nope"}).encode())[0], 403)
        self.assertEqual(self.f.handle_event(event("你好", token="nope"))[0], 403)          # 假冒的事件进不来
        self.assertEqual(self.f.handle_event(json.dumps({"encrypt": "xxx"}).encode())[0], 400)
        self.assertIn("Encrypt Key", self.f.view()["last_error"])                         # 面板上说清楚怎么改

    def test_message_to_trigger_dedupe_and_identity(self):
        self.f.handle_event(event("看下今天的数据"))
        self.f.handle_event(event("看下今天的数据"))                                      # 飞书重发同一个事件
        self.assertTrue(wait(lambda: len(self.got) >= 1))
        time.sleep(0.2)
        self.assertEqual(len(self.got), 1)
        t = self.got[0]
        self.assertEqual((t.actor, t.thread, t.addressed, t.scope, t.ref), ("JIUCHENG", "fs:om_1", True, "dm", "om_1"))
        self.f.handle_event(event("先看昨天的", mid="om_2", root="om_1", sender="ou_someone_else_abcdefgh"))
        self.assertTrue(wait(lambda: len(self.got) == 2))
        self.assertEqual((self.got[1].thread, self.got[1].actor), ("fs:om_1", "飞书:abcdefgh"))  # 回复链 = 同一个话题

    def test_group_mentions(self):
        self.f.handle_event(event("@_user_1 修一下后台", mid="om_g1", chat="group",
                                  mentions=[{"key": "@_user_1", "id": {"open_id": "ou_bot"}, "name": "opc 机器人"}]))
        self.f.handle_event(event("@_user_1 你看下", mid="om_g2", chat="group",
                                  mentions=[{"key": "@_user_1", "id": {"open_id": "ou_other"}, "name": "小王"}]))
        self.assertTrue(wait(lambda: len(self.got) == 2))
        by = {t.ref: t for t in self.got}
        self.assertTrue(by["om_g1"].addressed)
        self.assertEqual(by["om_g1"].text, "修一下后台")
        self.assertFalse(by["om_g2"].addressed)                                            # @ 的是别人
        self.assertEqual(by["om_g2"].text, "@小王 你看下")

    def test_reply_goes_to_original_message(self):
        self.f.reply("fs:om_1", "result", "做好了", "om_2")
        self.f.reply("fs:om_1", "answer", "在做", "")
        self.assertTrue(wait(lambda: len(self.fake.replies()) == 2))
        self.assertEqual(sorted(self.fake.replies()), [("om_1", "在做"), ("om_2", "做好了")])
        self.assertEqual(self.f.check()["ok"], True)
        bad = FeishuChannel("cli_1", "sec-wrong", "vt-1", post=self.fake)
        self.assertIn("App Secret", bad.check()["text"])


class JSONExecutor(Executor):
    """总管角色的假模型：记下提示词，回一个 JSON。"""

    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    def start(self, prompt, session=None, role="worker"):
        self.prompts.append(prompt)
        r = Run()
        r.finish(Result(self.answer, "sess-1"))
        return r


class GuideTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        for k in ("FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_VERIFICATION_TOKEN", "FEISHU_OWNER_OPEN_ID"):
            os.environ.pop(k, None)
        self.e, self.ch, self.hub = build(self.dir, "agent-t", "JIUCHENG", "mock", public_url="https://ex.com/opc")
        self.g = self.e.guide

    def tearDown(self):
        self.e.close()

    def test_views_for_every_panel_node(self):
        for node in ("in", "out", "gate", "decide", "spec", "router", "ticket", "ctx", "exec", "byom", "store", "needs", "wd", "sec"):
            v = self.g.view(node)
            self.assertTrue(v["title"] and v["explain"], node)
        self.assertIn("https://ex.com/opc/feishu/event", self.g.view("in")["steps"])
        self.assertIsNone(self.g.view("nope"))

    def test_apply_policy_validates_and_takes_effect(self):
        r = self.g.apply("gate", {"accept_mode": "sometimes"})
        self.assertFalse(r["ok"])
        r = self.g.apply("gate", {"accept_mode": "auto", "allowed": ["小王"],
                                  "rules": [{"id": "bug", "name": "报 bug 要修", "instruction": "有人报错并要求修时开工单", "speculative": True}]})
        self.assertTrue(r["ok"], r)
        P = self.e.policy
        self.assertEqual((P.accept_mode, P.default_allowed, [x.id for x in P.rules], P.rules[0].speculative),
                         ("auto", {"JIUCHENG", "小王"}, ["bug"], True))
        self.assertEqual(self.g.history("policy")[0]["changes"]["accept_mode"], "auto")      # 改动留痕
        self.assertFalse(self.g.apply("store", {"x": 1})["ok"])                                # 没有可改设置的环节

    def test_watchdog_apply_and_bounds(self):
        self.assertFalse(self.g.apply("wd", {"run_warn_s": 5})["ok"])
        self.assertFalse(self.g.apply("wd", {"run_warn_s": 3000, "run_max_s": 2000})["ok"])
        self.assertTrue(self.g.apply("wd", {"run_max_s": 3600})["ok"])
        self.assertEqual(self.e.watchdog.s["run_max_s"], 3600)

    def test_feishu_enable_secrets_kept_apart_and_survive_restart(self):
        r = self.g.apply("in", {"enabled": True, "app_id": "cli_9", "app_secret": "sec-right", "verification_token": "vt-9",
                                "owner_open_id": OWNER_OID})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["applied"]["app_secret"], "（已更新）")
        self.assertIn("feishu", self.e.channels)
        cur = self.g.view("in")["current"]
        self.assertEqual((cur["app_secret"], cur["verification_token"]), (True, True))         # 只显示填没填
        sec = os.path.join(self.dir, "secrets.json")
        if os.name != "nt":                                                                    # Windows 没有 Unix 权限位（服务器是 Linux）
            self.assertEqual(stat.S_IMODE(os.stat(sec).st_mode), 0o600)
        with open(os.path.join(self.dir, "settings.json"), encoding="utf-8") as f:
            self.assertNotIn("sec-right", f.read())
        self.assertTrue(self.g.apply("in", {"app_secret": ""})["ok"] is False)                 # 留空 = 不改
        self.e.close()
        e2, _, _ = build(self.dir, "agent-t", "JIUCHENG", "mock")                             # 重启
        self.assertIn("feishu", e2.channels)
        self.assertEqual(e2.guide.feishu.vt, "vt-9")
        e2.guide.apply("in", {"enabled": False})
        self.assertNotIn("feishu", e2.channels)
        e2.close()
        self.e, _, _ = build(self.dir, "agent-t", "JIUCHENG", "mock")

    def test_feishu_message_becomes_ticket_and_reply(self):
        self.g.apply("in", {"enabled": True, "app_id": "cli_9", "app_secret": "sec-right", "verification_token": "vt-9", "owner_open_id": OWNER_OID})
        fake = FakeFeishu()
        self.g.feishu.post = fake
        self.assertEqual(self.g.feishu.handle_event(event("整理周报", token="vt-9"))[0], 200)
        api = lambda path, payload: agent_api(self.hub, path, "POST", json.dumps(payload).encode(), "Bearer agent-t")[1]
        ag = Agent("x", "agent-t", MockExecutor(work_seconds=0.3), device="pc", poll=0.1, opener=api).start()
        self.assertTrue(wait(lambda: any("完成" in t or "做好了" in t for _, t in fake.replies()), 30), fake.replies())
        self.assertTrue(all(mid == "om_1" for mid, _ in fake.replies()))                       # 回复都在原消息下面
        ag.stopped.set()

    def test_ai_proposal_cannot_touch_secrets_and_needs_online_device(self):
        self.g.apply("in", {"enabled": True, "app_id": "cli_9", "app_secret": "sec-right", "verification_token": "vt-9"})
        self.assertFalse(self.g.ask("in", "怎么接飞书？")["ok"])                               # 执行端不在线：明说
        ex = JSONExecutor(json.dumps({"reply": "好的，先把 open_id 填上", "proposal": {"owner_open_id": OWNER_OID, "app_secret": "偷改", "enabled": True}}))
        api = lambda path, payload: agent_api(self.hub, path, "POST", json.dumps(payload).encode(), "Bearer agent-t")[1]
        ag = Agent("x", "agent-t", ex, device="pc", poll=0.1, opener=api).start()
        self.assertTrue(wait(lambda: self.g.view("in")["ai"]))
        r = self.g.ask("in", "帮我把飞书配好")
        self.assertTrue(r["ok"], r)
        self.assertTrue(wait(lambda: self.g.job(r["job"])["done"], 20))
        j = self.g.job(r["job"])
        self.assertEqual(j["reply"], "好的，先把 open_id 填上")
        self.assertEqual(j["proposal"], {"owner_open_id": OWNER_OID})                         # 密钥不能由 AI 改；没变的不算
        self.assertNotIn("sec-right", ex.prompts[0])                                           # 密钥不进提示词
        self.assertNotIn("vt-9", ex.prompts[0])
        self.assertEqual(self.g.feishu.owner_open_id, "")                                      # 没确认就没生效
        self.g.ask("in", "下一步呢")
        self.assertTrue(wait(lambda: len(ex.prompts) == 2))
        self.assertNotIn("你是 opcsuperagent 的配置向导", ex.prompts[1])                       # 续上会话，不重复长说明
        ag.stopped.set()

    def test_http_routes(self):
        import socket
        import threading
        from http.server import ThreadingHTTPServer
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(self.e, self.ch, self.hub, "owner-t", "JIUCHENG"))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"

        def call(path, body=None, tok=None):
            h = {"Content-Type": "application/json"}
            if tok:
                h["Authorization"] = "Bearer " + tok
            req = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None, h)
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as ex:
                return ex.code, json.loads(ex.read())
        try:
            self.assertEqual(call("/feishu/event", {"type": "url_verification", "challenge": "c"})[0], 404)   # 没启用
            self.assertEqual(call("/panel/api/guide/in")[0], 401)                                           # 要口令
            code, r = call("/panel/api/guide/in/apply", {"changes": {"enabled": True, "app_id": "cli_9", "app_secret": "s", "verification_token": "vt-9"}}, "owner-t")
            self.assertTrue(r["ok"], r)
            self.assertEqual(call("/feishu/event", {"type": "url_verification", "challenge": "c", "token": "vt-9"}), (200, {"challenge": "c"}))
            self.assertEqual(call("/panel/api/guide/wd", tok="owner-t")[1]["id"], "watchdog")
            self.e.guide.feishu.post = FakeFeishu()
            self.e.guide.feishu.app_secret = "sec-right"
            self.assertTrue(call("/panel/api/guide/in/test", {}, "owner-t")[1]["ok"])                     # 用面板上的环节名也能测
            call("/feishu/event", {"type": "url_verification", "challenge": "c", "token": "wrong"})
            lv = lambda: [x["level"] for x in self.e.guide.status("channels") if "问题" in x["text"]]
            self.assertEqual(lv(), ["bad"])
            time.sleep(0.01)
            call("/feishu/event", {"type": "url_verification", "challenge": "c", "token": "vt-9"})
            self.assertEqual(lv(), ["info"])                                                                # 之后成功了：不再标红
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
