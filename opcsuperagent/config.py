"""配置：一个 config.json（可以提交、可以给别人看）+ 一个 secrets.env（口令，只在本机，权限 600，不进 git）。
所有项都有默认值；`python -m opcsuperagent setup` 会把还没配置的项一项项问一遍。"""
import copy
import getpass
import json
import os
import secrets
import shutil
import socket

CONFIG_DIR_DEFAULT = "opc-config"
VERSION = 1

DEFAULTS = {
    "version": VERSION,
    "owner": "",                                  # 你在系统里的名字（允许名单里的第一个人）
    "role": "local",                              # local 一台电脑全包 · cloud 只做云端 · agent 只做执行端
    "server": {
        "host": "127.0.0.1",                      # 云端监听地址：只在本机用就 127.0.0.1；前面有 nginx 也用它
        "port": 8790,
        "public_url": "",                         # 执行端从哪里连云端，如 https://example.com 或 http://127.0.0.1:8790
        "data_dir": "./opc-data",                 # 数据库、Spill 文件
        "router": "remote",                       # remote 总管也交给执行端（用你的模型）· mock 不调模型，体验流程用
        "max_workers": 3,
    },
    "agent": {
        "device": "",                             # 这台电脑的名字
        "executor": "",                           # claude（Claude Code 命令行）· mock（不调模型）
        "cwd": "",                                # 执行器只在这个目录里干活
        "slots": 1,
        "roles": ["worker", "router"],
        "read_dirs": [],                          # 工作目录以外，执行器还能读的目录（本机配置，云端改不了；不要放口令所在的 opc-config）
    },
    "policy": {
        "accept_mode": "observe",                 # off / observe（推断只记录）/ auto
        "allowed": [],                            # 允许发起工作的人（默认就是 owner）
        "rules": [],                              # 团队规则：[{id, name, instruction, speculative}]
    },
    "events": {                                   # 事件入口 POST /event（口令 OPC_EVENT_TOKEN）：项目、脚本、监控发来的事
        "sources": {},                            # {来源: {"label": 显示名, "request": 这类事件来了要做什么（常设请求）}}
    },
    "tools": {"dir": "./tools"},                  # 工具箱：一个工具一个文件夹（tool.json），云端读这里
    "watchdog": {"enabled": True, "run_warn_s": 1200, "run_max_s": 2400, "max_retries": 2, "remind_after_s": 14400},
    "channels": {                                 # 现在只有网页聊天；飞书、GitHub 先留位置
        "web": {"enabled": True},
        "feishu": {"enabled": False, "note": "还没接：接口留好了，见 docs/08-setup.md"},
        "github": {"enabled": False, "note": "还没接"},
    },
}

EXAMPLE_RULES = [
    {"id": "ci-fix", "name": "CI 失败先试修", "instruction": "CI 机器人报【构建失败/测试失败】时，后台先复现并尝试修复；修不了就安静放弃",
     "speculative": True},
    {"id": "bug-fix", "name": "群里报 bug 要修", "instruction": "群里有人报【报错/崩了】并明确要修时开工单；讨论、偏好、别家的产品都不算",
     "speculative": False},
]

SECRET_KEYS = ("OPC_OWNER_TOKEN", "OPC_AGENT_TOKEN", "OPC_EVENT_TOKEN")   # 事件口令可选：登记了事件来源才要


def merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


class Config:
    def __init__(self, dir=CONFIG_DIR_DEFAULT):
        self.dir = os.path.abspath(dir)
        self.path = os.path.join(self.dir, "config.json")
        self.secrets_path = os.path.join(self.dir, "secrets.env")
        self.raw = {}
        self.data = copy.deepcopy(DEFAULTS)
        self.secrets = {}
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                self.raw = json.load(f)
            self.data = merge(DEFAULTS, self.raw)
        if os.path.exists(self.secrets_path):
            with open(self.secrets_path, encoding="utf-8") as f:
                for line in f:
                    if "=" in line and not line.lstrip().startswith("#"):
                        k, v = line.strip().split("=", 1)
                        self.secrets[k.strip()] = v.strip()
        for k in SECRET_KEYS:                     # 环境变量优先（容器、CI 里用）
            if os.environ.get(k):
                self.secrets[k] = os.environ[k]

    @property
    def exists(self):
        return os.path.exists(self.path)

    def get(self, dotted, default=None):
        cur = self.data
        for p in dotted.split("."):
            if not isinstance(cur, dict) or p not in cur:
                return default
            cur = cur[p]
        return cur

    def set(self, dotted, value):
        cur = self.data
        parts = dotted.split(".")
        for p in parts[:-1]:
            cur = cur.setdefault(p, {})
        cur[parts[-1]] = value

    def configured(self, dotted):
        """这一项是不是用户自己配置过（不是默认值、也不是空）。"""
        cur = self.raw
        for p in dotted.split("."):
            if not isinstance(cur, dict) or p not in cur:
                return False
            cur = cur[p]
        return cur not in ("", None, [])

    def save(self):
        os.makedirs(self.dir, exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        self.raw = copy.deepcopy(self.data)
        if self.secrets:
            with open(self.secrets_path, "w", encoding="utf-8") as f:
                f.write("# opcsuperagent 口令。不要提交到 git，不要发给别人。\n")
                for k in SECRET_KEYS:
                    if self.secrets.get(k):
                        f.write(f"{k}={self.secrets[k]}\n")
            try:
                os.chmod(self.secrets_path, 0o600)
            except OSError:
                pass

    # ---- 常用的派生值
    def owner(self):
        return self.data["owner"] or default_owner()

    def allowed(self):
        return sorted(set(self.data["policy"]["allowed"] or []) | {self.owner()})

    def data_dir(self):
        d = self.data["server"]["data_dir"]
        return d if os.path.isabs(d) else os.path.normpath(os.path.join(os.path.dirname(self.dir), d))

    def server_url(self):
        s = self.data["server"]
        return (s["public_url"] or f"http://{'127.0.0.1' if s['host'] in ('0.0.0.0', '') else s['host']}:{s['port']}").rstrip("/")

    def tools_dir(self):
        d = self.data["tools"]["dir"]
        return d if os.path.isabs(d) else os.path.normpath(os.path.join(os.path.dirname(self.dir), d))

    def agent_cwd(self):
        return self.data["agent"]["cwd"] or os.getcwd()

    def executor(self):
        return self.data["agent"]["executor"] or ("claude" if shutil.which("claude") else "mock")

    def device(self):
        return self.data["agent"]["device"] or socket.gethostname()


def default_owner():
    try:
        return getpass.getuser() or "me"
    except Exception:
        return "me"


def new_token():
    return secrets.token_urlsafe(24)


def problems(cfg):
    """配置里还缺什么、哪里不对（doctor 和 start 用）。返回 [(级别, 说明)]，级别 error 会挡住启动。"""
    out = []
    d, role = cfg.data, cfg.data["role"]
    if not cfg.exists:
        out.append(("error", f"还没有配置：先运行 python -m opcsuperagent setup（会生成 {cfg.path}）"))
        return out
    if role not in ("local", "cloud", "agent"):
        out.append(("error", f"role 只能是 local / cloud / agent，现在是 {role}"))
    if role in ("local", "cloud"):
        o, a = cfg.secrets.get("OPC_OWNER_TOKEN"), cfg.secrets.get("OPC_AGENT_TOKEN")
        if not o or not a:
            out.append(("error", "缺口令：重新运行 setup，或者 python -m opcsuperagent token --new"))
        elif o == a:
            out.append(("error", "两个口令不能一样"))
        if not (1 <= int(d["server"]["port"]) <= 65535):
            out.append(("error", "端口不对"))
        if d["server"]["host"] == "0.0.0.0":
            out.append(("warn", "云端监听 0.0.0.0：别人也能连到它。正式用请放在 HTTPS（nginx）后面，host 改回 127.0.0.1"))
        if d["server"]["router"] not in ("remote", "mock"):
            out.append(("error", "server.router 只能是 remote / mock"))
    if role in ("local", "agent"):
        if not cfg.secrets.get("OPC_AGENT_TOKEN"):
            out.append(("error", "执行端缺口令 OPC_AGENT_TOKEN（从云端那台电脑的 opc-config/secrets.env 里拿）"))
        ex = cfg.executor()
        if ex == "claude" and not shutil.which("claude"):
            out.append(("error", "执行器是 claude，但找不到 claude 命令：先安装 Claude Code 并登录，或者把 agent.executor 改成 mock"))
        if ex not in ("claude", "mock"):
            out.append(("error", "agent.executor 只能是 claude / mock"))
        if not os.path.isdir(cfg.agent_cwd()):
            out.append(("error", f"执行端工作目录不存在：{cfg.agent_cwd()}"))
        conf = os.path.normcase(os.path.abspath(cfg.dir))
        for rd in d["agent"].get("read_dirs") or []:
            a = os.path.normcase(os.path.abspath(rd))
            if not os.path.isdir(rd):
                out.append(("warn", f"agent.read_dirs 里的目录不存在，会跳过：{rd}"))
            elif conf == a or conf.startswith(a.rstrip("\\/") + os.sep):
                out.append(("error", f"agent.read_dirs 不能包含配置目录（里面有口令）：{rd}"))
        if role == "agent" and not d["server"]["public_url"]:
            out.append(("error", "只做执行端时要填云端地址 server.public_url"))
    if d["policy"]["accept_mode"] not in ("off", "observe", "auto"):
        out.append(("error", "policy.accept_mode 只能是 off / observe / auto"))
    if d["policy"]["accept_mode"] == "auto" and not d["policy"]["rules"]:
        out.append(("warn", "接单模式是 auto 但没有规则：推断候选一律不开工单（只处理明确请求）"))
    for name, src in (d["events"]["sources"] or {}).items():
        if not isinstance(src, dict) or not str(src.get("request", "")).strip():
            out.append(("error", f"事件来源 {name} 要写 request：这类事件来了要做什么"))
    if d["events"]["sources"] and role in ("local", "cloud") and not cfg.secrets.get("OPC_EVENT_TOKEN"):
        out.append(("warn", "登记了事件来源但没有 OPC_EVENT_TOKEN：事件入口不会打开"))
    for name, ch in d["channels"].items():
        if name != "web" and ch.get("enabled"):
            out.append(("warn", f"信道 {name} 还没实现，先忽略"))
    return out
