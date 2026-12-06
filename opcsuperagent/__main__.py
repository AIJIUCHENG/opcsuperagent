"""命令行入口：python -m opcsuperagent <命令>（pip 安装后也可以直接用 opcsuperagent <命令>）

  setup            引导配置：只问还没配置的项（--all 全部重来，--yes 全用默认）
  doctor           检查环境和配置
  start            按配置启动：local 云端 + 本机执行端 / cloud 只启动云端 / agent 只启动执行端
  token            看口令（--show）或换新口令（--new）
  demo             终端里把所有场景跑一遍（不调模型，不需要配置）
  panel-demo       模拟流量驱动的面板（不调模型，不需要配置）：http://127.0.0.1:8797/
  site             设计网页（含在线演示、模拟面板、代码浏览）：http://127.0.0.1:8796/
  test             跑验收测试
  tool             调工具箱里的工具（执行端上用）：tool 列出全部 · tool 名字 --参数 值 [--ticket 工单号]

所有命令都可以加 --config 目录（默认 ./opc-config）。"""
import argparse
import os
import platform
import shutil
import sys
import time

from . import __version__
from .config import Config, new_token, problems


def cmd_setup(a):
    from .wizard import run
    run(a.config, auto=a.yes, ask_all=a.all)


def cmd_doctor(a):
    cfg = Config(a.config)
    ok = True
    print(f"opcsuperagent {__version__} · Python {platform.python_version()} · {platform.system()}")
    if sys.version_info < (3, 10):
        print("  ✗ 需要 Python 3.10 或更新")
        ok = False
    else:
        print("  ✓ Python 版本")
    print(f"  {'✓' if shutil.which('claude') else '·'} Claude Code 命令行：{shutil.which('claude') or '没找到（用 mock 执行器也能体验）'}")
    print(f"  配置：{cfg.path}{'' if cfg.exists else '（还没有）'}")
    if cfg.exists:
        print(f"  角色：{cfg.data['role']} · 你：{cfg.owner()} · 执行器：{cfg.executor()} · 云端：{cfg.server_url()}")
    for level, msg in problems(cfg):
        print(f"  {'✗' if level == 'error' else '!'} {msg}")
        ok = ok and level != "error"
    if cfg.exists and cfg.data["role"] in ("local", "cloud"):
        import socket
        s = socket.socket()
        try:
            s.bind((cfg.data["server"]["host"], int(cfg.data["server"]["port"])))
            print(f"  ✓ 端口 {cfg.data['server']['port']} 可用")
        except OSError:
            print(f"  ! 端口 {cfg.data['server']['port']} 被占用（如果是 opcsuperagent 自己在跑，可以忽略）")
        finally:
            s.close()
    print("没有问题，可以 start。" if ok else "有问题，按上面的提示改。")
    return 0 if ok else 1


def read_dirs(cfg):
    """工作目录以外执行器能读的目录（--add-dir）：只认本机配置 agent.read_dirs，跳过不存在的和含配置目录（口令）的。"""
    conf = os.path.normcase(os.path.abspath(cfg.dir))
    out = []
    for d in cfg.data["agent"].get("read_dirs") or []:
        a = os.path.abspath(d)
        n = os.path.normcase(a)
        if os.path.isdir(a) and not (conf == n or conf.startswith(n.rstrip("\\/") + os.sep)):
            out.append(a)
    return out


def make_executor(cfg):
    if cfg.executor() == "claude":
        from .executors.claude_code import ClaudeCodeExecutor
        return ClaudeCodeExecutor(cwd=os.path.abspath(cfg.agent_cwd()), allow_bash=[tool_command(cfg)], add_dirs=read_dirs(cfg))
    from .executors.mock import MockExecutor
    return MockExecutor(work_seconds=(2, 6), think_seconds=(0.5, 1.5))


def start_agent(cfg, server=None):
    from .daemon import Agent
    ag = cfg.data["agent"]
    agent = Agent((server or cfg.server_url()) + "/agent", cfg.secrets["OPC_AGENT_TOKEN"], make_executor(cfg), cfg.device(),
                  int(ag["slots"]), roles=ag["roles"])
    for i in range(30):                                 # 云端刚启动 / 网络慢：等它一会儿
        try:
            agent.start()
            break
        except OSError as ex:
            if i == 29:
                raise SystemExit(f"连不上云端 {server or cfg.server_url()}：{ex}")
            time.sleep(1)
    agent.tool_cmd = tool_command(cfg)
    print(f"执行端 {agent.device} 已连上 {server or cfg.server_url()}：执行器 {cfg.executor()}，工作目录 {cfg.agent_cwd()}，并发 {ag['slots']}", flush=True)
    return agent


def cmd_start(a):
    cfg = Config(a.config)
    errs = [m for lv, m in problems(cfg) if lv == "error"]
    if errs:
        print("还不能启动：\n  " + "\n  ".join(errs))
        return 1
    role = a.role or cfg.data["role"]
    from .cloud import serve
    if role == "cloud":
        serve(cfg)
        return 0
    if role == "agent":
        start_agent(cfg)
    else:
        srv, e = serve(cfg, block=False)
        start_agent(cfg, f"http://127.0.0.1:{cfg.data['server']['port']}")
        print(f"\n打开 {cfg.server_url()}/ 开始用（口令见 python -m opcsuperagent token --show）。Ctrl+C 退出。", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        print("\n再见。")
    return 0


def cmd_token(a):
    cfg = Config(a.config)
    if not cfg.exists:
        print("还没有配置：先运行 python -m opcsuperagent setup")
        return 1
    if a.new:
        if cfg.data["role"] == "agent":
            print("执行端的口令由云端生成：在云端换新后，把新的 OPC_AGENT_TOKEN 填进这里的 secrets.env")
            return 1
        cfg.secrets["OPC_OWNER_TOKEN"], cfg.secrets["OPC_AGENT_TOKEN"] = new_token(), new_token()
        cfg.save()
        print("换好了。重启云端生效；别的电脑上的执行端要换成新的 OPC_AGENT_TOKEN。")
    if a.show or a.new:
        for k in ("OPC_OWNER_TOKEN", "OPC_AGENT_TOKEN"):
            if cfg.secrets.get(k):
                print(f"{k}={cfg.secrets[k]}")
    else:
        print(f"口令在 {cfg.secrets_path}。看：--show；换新：--new")
    return 0


def cmd_demo(a):
    from .demo import main
    main()


def cmd_panel_demo(a):
    from .panel import serve
    from .simulate import Simulation
    sim = Simulation(speed=a.speed).start()
    serve(lambda: sim.engine, a.port)


def cmd_site(a):
    from .site import serve
    serve(a.port)


def tool_command(cfg):
    """执行器在工作目录里调工具箱的命令，尽量短、不带引号和盘符（Claude Code 按命令前缀放行，见 ClaudeCodeExecutor.allow_bash）：
    PATH 里有同一个 python 就只写 python；启动脚本写相对工作目录的路径；配置目录是默认的就不写。"""
    py = sys.executable
    if os.path.basename(py).lower() == "pythonw.exe":    # 后台用 pythonw 跑的：换成有输出的 python.exe
        alt = os.path.join(os.path.dirname(py), "python.exe")
        py = alt if os.path.exists(alt) else py
    name = os.path.splitext(os.path.basename(py))[0]
    found = shutil.which(name)
    if found and os.path.normcase(os.path.realpath(found)) == os.path.normcase(os.path.realpath(py)):
        py = name
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(here, "scripts", "opc_tool.py")
    try:
        script = os.path.relpath(script, os.path.abspath(cfg.agent_cwd()))
    except ValueError:                                  # 不在同一个盘：只能写完整路径
        pass
    q = lambda p: f'"{p}"' if " " in p else p
    out = f"{q(py.replace(os.sep, '/'))} {q(script.replace(os.sep, '/'))}"
    if os.path.normcase(cfg.dir) != os.path.normcase(os.path.join(here, "opc-config")):
        out += f" --config {q(cfg.dir.replace(os.sep, '/'))}"
    return out + " tool"


def cmd_tool(a):
    import json
    import urllib.error
    import urllib.request
    cfg = Config(a.config)
    tok = cfg.secrets.get("OPC_AGENT_TOKEN")
    if not tok:
        print("这台电脑没有执行端口令 OPC_AGENT_TOKEN")
        return 1
    rest, inputs, ticket = list(a.args), {}, 0
    name = rest.pop(0) if rest and not rest[0].startswith("--") else ""
    while rest:
        k = rest.pop(0)
        if not k.startswith("--") or not rest:
            print(f"参数写法：--名字 值（{k} 不对）")
            return 1
        v = rest.pop(0)
        if k == "--ticket":
            ticket = v
        else:
            inputs[k[2:]] = v
    base = (cfg.server_url() if cfg.data["role"] == "agent" else f"http://127.0.0.1:{cfg.data['server']['port']}") + "/agent/tools"
    from urllib.parse import quote
    req = urllib.request.Request(base + ("/" + quote(name) if name else ""), json.dumps(
        {"device": cfg.device(), "inputs": inputs, "ticket": ticket}).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + tok})
    try:
        with urllib.request.urlopen(req, timeout=660) as r:
            res = json.loads(r.read())
    except (urllib.error.URLError, OSError) as ex:
        print(f"连不上中台：{ex}")
        return 1
    if not name:
        print("\n".join(res.get("tools") or ["（工具箱里还没有工具）"]))
        return 0
    if res.get("output"):
        print(res["output"])
    if not res.get("ok"):
        print("失败：" + (res.get("error") or ""), file=sys.stderr)
        return 1
    return 0


def cmd_test(a):
    import unittest
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isdir(os.path.join(here, "tests")):
        print("测试在源码仓库里：git clone 之后在仓库目录运行 python -m opcsuperagent test")
        return 1
    sys.path.insert(0, here)
    suite = unittest.defaultTestLoader.discover(os.path.join(here, "tests"))
    return 0 if unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful() else 1


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):              # Windows 控制台不是 UTF-8 时，中文提示不能让程序崩掉
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="opcsuperagent", description="opcsuperagent：你只跟一个总管说话，它把每件事交给独立的执行器并行去做。")
    ap.add_argument("--config", default="opc-config", help="配置目录（默认 ./opc-config）")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("setup", help="引导配置")
    p.add_argument("--all", action="store_true", help="全部重新问一遍")
    p.add_argument("--yes", "-y", action="store_true", help="不问，全用默认")
    p.set_defaults(fn=cmd_setup)
    sub.add_parser("doctor", help="检查环境和配置").set_defaults(fn=cmd_doctor)
    p = sub.add_parser("start", help="按配置启动")
    p.add_argument("role", nargs="?", choices=["local", "cloud", "agent"], help="临时指定角色（默认用配置里的）")
    p.set_defaults(fn=cmd_start)
    p = sub.add_parser("token", help="看 / 换口令")
    p.add_argument("--show", action="store_true")
    p.add_argument("--new", action="store_true")
    p.set_defaults(fn=cmd_token)
    sub.add_parser("demo", help="终端演示（不需要配置）").set_defaults(fn=cmd_demo)
    p = sub.add_parser("panel-demo", help="模拟流量的面板（不需要配置）")
    p.add_argument("--port", type=int, default=8797)
    p.add_argument("--speed", type=float, default=1.0)
    p.set_defaults(fn=cmd_panel_demo)
    p = sub.add_parser("site", help="设计网页（不需要配置）")
    p.add_argument("--port", type=int, default=8796)
    p.set_defaults(fn=cmd_site)
    sub.add_parser("test", help="跑验收测试").set_defaults(fn=cmd_test)
    p = sub.add_parser("tool", help="调工具箱里的工具")
    p.add_argument("args", nargs=argparse.REMAINDER)
    p.set_defaults(fn=cmd_tool)
    a = ap.parse_args(argv)
    if not a.cmd:
        print(__doc__)
        return 0
    if a.cmd == "start" and not Config(a.config).exists:   # 从 0 开始：没配置就先引导
        print("还没有配置，先做引导配置。\n")
        cmd_setup(argparse.Namespace(config=a.config, yes=False, all=False))
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
