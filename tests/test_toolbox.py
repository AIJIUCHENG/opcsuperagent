"""工具箱：登记校验、调用（命令 / HTTP）、参数只收声明过的、自检变化发事件、网关的权限、提示词里的工具清单。"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from opcsuperagent.cloud import build, tools_api
from opcsuperagent.daemon import Agent
from opcsuperagent.executors.base import Executor, Result, Run
from opcsuperagent.toolbox import Toolbox, ToolError, parse, run

ECHO = "import sys, json; print(json.dumps({'got': sys.argv[1:]}))\n"


def make_tools(root, extra=None):
    os.makedirs(os.path.join(root, "回声"))
    with open(os.path.join(root, "回声", "run.py"), "w", encoding="utf-8") as f:
        f.write(ECHO)
    tools = {"回声": {"desc": "原样返回参数", "when": "测试", "inputs": {"text": {"desc": "要说的话", "required": True}},
                      "call": {"command": [sys.executable, "run.py", "{text}"]},
                      "check": {"inputs": {"text": "ping"}, "expect": "ping", "every_hours": 1}},
             "发布": {"desc": "会改东西", "when": "要发布时", "writes": True, "inputs": {"text": {"desc": "内容"}},
                      "call": {"command": [sys.executable, "-c", "print('published')"]}},
             "坏的": {"desc": "没写 when"}}
    tools.update(extra or {})
    for name, d in tools.items():
        os.makedirs(os.path.join(root, name), exist_ok=True)
        with open(os.path.join(root, name, "tool.json"), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
    return root


class Parse(unittest.TestCase):
    def test_validation(self):
        ok = {"desc": "d", "when": "w", "inputs": {"url": {"pattern": "douyin"}}, "call": {"http": {"url": "http://127.0.0.1:1/p?u={url}"}}}
        self.assertEqual(parse("抖音下载", ok)["call"]["http"]["method"], "GET")
        bad = [({"when": "w", "call": {"command": ["x"]}}, "desc"),
               ({**ok, "call": {"command": ["x", "{token}"]}}, "没声明的参数"),
               ({**ok, "inputs": {"url": {"pattern": "("}}}, "pattern"),
               ({**ok, "call": {"http": {"url": "file:///etc/passwd"}}}, "http(s)"),
               ({**ok, "check": {"inputs": {"url": "x"}}}, "expect"),
               ({**ok, "check": {"inputs": {"url": "baidu"}, "expect": "a"}}, "格式不对")]
        for d, why in bad:
            with self.assertRaises(ToolError) as cm:
                parse("t", d)
            self.assertIn(why, str(cm.exception))
        with self.assertRaises(ToolError):
            parse("a/b", ok)                                     # 文件夹名不能带路径
        for call in ({"http": {"url": "http://x/?k={env:OPC_TOOL_K}"}}, {"http": {"url": "http://x/", "headers": {"A": "{env:OPC_OWNER_TOKEN}"}}},
                     {"command": ["x", "{env:OPC_TOOL_K}"]}):
            with self.assertRaises(ToolError):                   # 口令只能放 headers，只认 OPC_TOOL_ 开头的
                parse("t", {**ok, "call": call})
        self.assertEqual(parse("t", {**ok, "call": {"http": {"url": "http://x/", "headers": {"X-Key": "{env:OPC_TOOL_DTK}"}}}})["call"]["http"]["headers"],
                         {"X-Key": "{env:OPC_TOOL_DTK}"})


class Calls(unittest.TestCase):
    def setUp(self):
        self.root = make_tools(tempfile.mkdtemp())
        self.tb = Toolbox(self.root)

    def test_load_command_and_inputs(self):
        self.assertEqual(sorted(self.tb.tools), ["发布", "回声"])
        self.assertIn("when", self.tb.errors["坏的"])
        r = self.tb.call("回声", {"text": "a b; rm -rf /"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(json.loads(r["output"])["got"], ["a b; rm -rf /"])     # 整个当一个参数，不经过 shell
        self.assertIn("没有这些参数", self.tb.call("回声", {"text": "x", "cmd": "y"})["error"])
        self.assertIn("缺参数", self.tb.call("回声", {})["error"])
        self.assertIn("没有这个工具", self.tb.call("别的", {})["error"])
        self.assertIn("会改东西", self.tb.call("发布", {})["error"])
        self.assertTrue(self.tb.call("发布", {}, may_write=True)["ok"])

    def test_http_tool(self):
        seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                seen.append(self.headers.get("X-Key"))
                self.send_response(200); self.end_headers(); self.wfile.write(b'{"play_addr": "https://v/1.mp4"}')
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            t = parse("dl", {"desc": "d", "when": "w", "inputs": {"url": {"required": True}},
                             "call": {"http": {"method": "POST", "url": f"http://127.0.0.1:{srv.server_address[1]}/parse?q={{url}}",
                                               "json": {"url": "{url}"}, "headers": {"X-Key": "k-{env:OPC_TOOL_TEST_KEY}"}}}})
            os.environ["OPC_TOOL_TEST_KEY"] = "s3"
            r = run(t, {"url": "https://v.douyin.com/a&b"})
            self.assertTrue(r["ok"], r)
            self.assertEqual(seen[0], ("/parse?q=https%3A%2F%2Fv.douyin.com%2Fa%26b", {"url": "https://v.douyin.com/a&b"}))
            self.assertEqual(seen[1], "k-s3")
        finally:
            srv.shutdown(); srv.server_close()

    def test_check_reports_only_changes(self):
        said = []
        tb = Toolbox(self.root, on_change=said.append)
        self.assertEqual(tb.due(), ["回声"])
        self.assertTrue(tb.check("回声")["ok"])
        self.assertEqual(said, [])                                     # 第一次就通过：不打扰
        tb.tools["回声"]["check"]["expect"] = "pong"
        self.assertFalse(tb.check("回声")["ok"])
        tb.check("回声")
        self.assertEqual(len(said), 1)                                 # 坏了只说一次
        self.assertIn("自检失败", said[0])
        tb.tools["回声"]["check"]["expect"] = "ping"
        tb.check("回声")
        self.assertIn("恢复", said[1])
        self.assertEqual(tb.due(), [])


class JobPrompt(Executor):
    def __init__(self):
        self.prompts = []

    def start(self, prompt, session=None, role="worker"):
        self.prompts.append(prompt)
        r = Run()
        r.finish(Result(text='{"report": "ready", "result": "ok"}'))
        return r


class Gateway(unittest.TestCase):
    def setUp(self):
        self.root = make_tools(tempfile.mkdtemp())
        self.e, self.ch, self.hub = build(tempfile.mkdtemp(), "agent-t", "JIUCHENG", "mock", tools_dir=self.root)

    def tearDown(self):
        for _ in range(100):                                      # 等总管把事件处理完再关库
            if not self.e.router_busy:
                break
            time.sleep(0.05)
        time.sleep(0.2)
        self.e.close()

    def test_writes_tool_needs_running_ticket_from_a_person(self):
        self.assertIn("会改东西", tools_api(self.e, "发布", {"inputs": {}})[1]["error"])
        self.e.receive(self.ch.say("帮我发布一下"))
        k = None
        for _ in range(100):
            k = next(iter(self.e.tickets.values()), None)
            if k:
                break
            time.sleep(0.05)
        with self.e.lock:
            self.e.running.add(k.id)                                 # 正在跑（执行端在做）
        self.assertTrue(tools_api(self.e, "发布", {"ticket": k.id, "inputs": {}})[1]["ok"])
        self.assertIn("发布", "\n".join(tools_api(self.e, "", {})[1]["tools"]))
        prompt = self.e._worker_prompt(k, [])
        self.assertIn("{opc-tool} 工具名", prompt)
        self.assertIn(f"--ticket {k.id}", prompt)
        self.assertIn("- 回声：原样返回参数", prompt)

    def test_failed_selfcheck_becomes_event(self):
        self.e.toolbox.tools["回声"]["check"]["expect"] = "pong"
        self.e.toolbox.check("回声")
        msgs = [m for m in self.ch.messages if m["who"] == "事件·工具箱"]
        self.assertEqual(len(msgs), 1)
        self.assertIn("自检失败", msgs[0]["text"])

    def test_daemon_fills_tool_command(self):
        ex = JobPrompt()
        jobs = [{"job": "j1", "prompt": "用 {opc-tool} 回声 --text hi", "role": "worker"}]
        api = lambda path, payload: {"job": jobs.pop()} if path == "/claim" and jobs else {"ok": True, "job": None}
        ag = Agent("x", "t", ex, device="pc", opener=api)
        ag.tool_cmd = '"py" "opc_tool.py" --config "c" tool'
        ag.work_JIUCHENG(wait=0)
        self.assertEqual(ex.prompts, ['用 "py" "opc_tool.py" --config "c" tool 回声 --text hi'])


class ExecutorAllow(unittest.TestCase):
    def test_only_worker_may_run_the_tool_command(self):
        from unittest import mock
        from opcsuperagent.executors import claude_code
        seen = []

        class P:
            returncode = 0

            def __init__(self, cmd, **k):
                seen.append(cmd)

            def communicate(self, *a, **k):
                return b'{"result": "ok", "session_id": "s"}', b""
        ex = claude_code.ClaudeCodeExecutor(allow_bash=["python ../../scripts/opc_tool.py tool"])
        with mock.patch.object(claude_code.shutil, "which", return_value="claude"), mock.patch.object(claude_code.subprocess, "Popen", P):
            ex.run("x", role="worker")
            ex.run("x", role="router")
        self.assertIn("Bash(python ../../scripts/opc_tool.py tool:*),PowerShell(python ../../scripts/opc_tool.py tool *)", seen[0])
        self.assertNotIn("--allowedTools", seen[1])                 # 总管只读，什么命令都不放行
        self.assertIn("--disallowedTools", seen[1])


if __name__ == "__main__":
    unittest.main()
