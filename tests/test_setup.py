"""封包与引导配置的验收：从 0 开始，引导配置 → 检查 → 启动 → 用起来。"""
import io
import json
import os
import socket
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout

from opcsuperagent.__main__ import main, start_agent
from opcsuperagent.cloud import serve
from opcsuperagent.config import Config, problems
from opcsuperagent.wizard import run


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def quiet(fn, *a, **kw):
    with redirect_stdout(io.StringIO()) as out:
        r = fn(*a, **kw)
    return r, out.getvalue()


class Wizard(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.join(tempfile.mkdtemp(), "opc-config")

    def test_defaults_with_yes(self):
        cfg, _ = quiet(run, self.dir, auto=True)
        self.assertEqual(cfg.data["role"], "local")
        self.assertTrue(cfg.owner())
        self.assertNotEqual(cfg.secrets["OPC_OWNER_TOKEN"], cfg.secrets["OPC_AGENT_TOKEN"])
        if os.name == "posix":
            self.assertEqual(os.stat(cfg.secrets_path).st_mode & 0o777, 0o600)    # 口令文件只有自己能读
        with open(cfg.path, encoding="utf-8") as f:
            self.assertNotIn(cfg.secrets["OPC_OWNER_TOKEN"], f.read())            # 口令不进 config.json

    def test_scripted_answers(self):
        work = tempfile.mkdtemp()
        answers = ["JIUCHENG", "1", "8899", "./data", "2", "2", work, "2", "JIUCHENG-pc", "3", "小王，小李", "y", "n", "60", "1"]
        cfg, out = quiet(run, self.dir, answers=answers)
        d = cfg.data
        self.assertEqual((d["owner"], d["role"], d["server"]["port"], d["server"]["router"]), ("JIUCHENG", "local", 8899, "mock"))
        self.assertEqual((d["agent"]["executor"], d["agent"]["cwd"], d["agent"]["slots"]), ("mock", work, 2))
        self.assertEqual(d["policy"]["accept_mode"], "auto")
        self.assertEqual(d["policy"]["allowed"], ["JIUCHENG", "小李", "小王"])
        self.assertEqual(len(d["policy"]["rules"]), 2)
        self.assertEqual((d["watchdog"]["run_max_s"], d["watchdog"]["max_retries"]), (3600, 1))
        self.assertEqual([lv for lv, _ in problems(cfg) if lv == "error"], [])

    def test_rerun_only_asks_missing(self):
        quiet(run, self.dir, auto=True)
        cfg = Config(self.dir)
        tok = cfg.secrets["OPC_OWNER_TOKEN"]
        del cfg.raw["agent"]["slots"]                                             # 模拟：新版本多了一项没配置
        with open(cfg.path, "w", encoding="utf-8") as f:
            json.dump(cfg.raw, f)
        cfg2, out = quiet(run, self.dir, answers=["3"])
        self.assertIn("同时做几件事", out)
        self.assertNotIn("这台电脑做什么", out)                                    # 配过的不再问
        self.assertEqual(cfg2.data["agent"]["slots"], 3)
        self.assertEqual(cfg2.secrets["OPC_OWNER_TOKEN"], tok)                    # 口令不会被换掉

    def test_agent_only(self):
        cfg, _ = quiet(run, self.dir, answers=["JIUCHENG", "3", "2", tempfile.gettempdir(), "1", "office", "https://example.com", "1", "", "y", "agent-token-x"])
        self.assertEqual(cfg.data["role"], "agent")
        self.assertEqual(cfg.secrets, {"OPC_AGENT_TOKEN": "agent-token-x"})
        self.assertEqual(cfg.server_url(), "https://example.com")
        self.assertEqual([lv for lv, _ in problems(cfg) if lv == "error"], [])

    def test_problems_block_start(self):
        cfg = Config(self.dir)
        self.assertEqual(problems(cfg)[0][0], "error")                            # 没配置
        r, out = quiet(main, ["--config", self.dir, "doctor"])
        self.assertEqual(r, 1)


class FromZero(unittest.TestCase):
    def test_setup_start_use(self):
        """别人从 0 开始：引导配置（全默认 + mock）→ 启动 → 网页聊天说一句 → 本机执行端做完。"""
        d = tempfile.mkdtemp()
        cdir = os.path.join(d, "opc-config")
        port = free_port()
        quiet(run, cdir, answers=["tester", "1", str(port), os.path.join(d, "data"), "2", "2", d, "1", "pc", "2", "", "n", "y"])
        cfg = Config(cdir)
        self.assertEqual(quiet(main, ["--config", cdir, "doctor"])[0], 0)
        (srv, e), _ = quiet(serve, cfg, block=False)
        ag, _ = quiet(start_agent, cfg, f"http://127.0.0.1:{port}")
        tok = cfg.secrets["OPC_OWNER_TOKEN"]
        req = urllib.request.Request(f"http://127.0.0.1:{port}/chat/say", json.dumps({"text": "整理周报"}).encode(),
                                     {"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()
        end = time.time() + 20
        got = []
        while time.time() < end and not any(m["purpose"] == "result" for m in got):
            r = urllib.request.Request(f"http://127.0.0.1:{port}/chat/messages", headers={"Authorization": "Bearer " + tok})
            got = json.loads(urllib.request.urlopen(r, timeout=5).read())["messages"]
            time.sleep(0.3)
        self.assertTrue(any(m["purpose"] == "result" for m in got))
        self.assertEqual(e.policy.accept_mode, "observe")                          # 配置里的策略生效了
        ag.stopped.set()
        srv.shutdown()
        e.close()

    def test_about_public_panel_private(self):
        """云端带“说明”（设计网页 + 模拟面板）：不要口令、没有真实数据；真实面板和聊天仍然要口令；挂在 /opc/ 下跳转也对。"""
        d = tempfile.mkdtemp()
        cdir = os.path.join(d, "opc-config")
        port = free_port()
        quiet(run, cdir, answers=["tester", "1", str(port), os.path.join(d, "data"), "2", "2", d, "1", "pc", "2", "", "n", "y"])
        (srv, e), _ = quiet(serve, Config(cdir), block=False)
        base = f"http://127.0.0.1:{port}"
        get = lambda path, **h: urllib.request.urlopen(urllib.request.Request(base + path, headers=h), timeout=10)
        try:
            self.assertIn("双层架构", get("/about/").read().decode("utf-8"))
            files = json.loads(get("/about/api/tree").read())["files"]
            self.assertIn("README.md", files)
            self.assertFalse(any(f.startswith("opc-config") for f in files))            # 本机配置和口令不会被看到
            self.assertIn("needs", json.loads(get("/about/panel/api/overview").read()))  # 模拟面板，不要口令
            for path in ("/panel/api/overview", "/chat/messages"):                       # 真实数据要口令
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    get(path)
                self.assertEqual(cm.exception.code, 401)
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *a, **k):
                    return None
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.build_opener(NoRedirect).open(base + "/about", timeout=5)
            self.assertEqual(cm.exception.headers["Location"], "about/")                 # 相对地址：/opc/about → /opc/about/
        finally:
            srv.shutdown()
            e.close()


if __name__ == "__main__":
    unittest.main()
