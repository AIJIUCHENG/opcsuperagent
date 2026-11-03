"""引导配置：python -m opcsuperagent setup
只问还没配置的项（重新运行不会把已经配好的推翻；想全部重来加 --all）；每一问都有默认值，直接回车就用默认。
--yes：一个问题都不问，全用默认（本机全包 + 自动检测执行器），适合第一次快速体验或者 CI。"""
import os
import shutil

from .config import EXAMPLE_RULES, Config, default_owner, new_token, problems
from .watchdog import human

ROLE_TEXT = {"local": "一台电脑全包（云端 + 执行端都在这台，最适合先测试）", "cloud": "只做云端（放服务器上，执行端在别的电脑）",
             "agent": "只做执行端（这台电脑干活，连别处的云端）"}


class Asker:
    """问问题。测试时换成脚本化的回答；--yes 时全部用默认。"""

    def __init__(self, auto=False, answers=None, out=print):
        self.auto, self.answers, self.out = auto, list(answers or []), out
        self.scripted = answers is not None

    def raw(self, prompt):
        if self.auto:
            return ""
        if self.answers:
            a = self.answers.pop(0)
            self.out(f"{prompt}{a}")
            return a
        if self.scripted:
            raise RuntimeError(f"脚本化回答用完了，还在问：{prompt}")
        return input(prompt)

    def text(self, q, default=""):
        a = self.raw(f"{q}{f' [{default}]' if default != '' else ''}：").strip()
        return a or default

    def choice(self, q, options, default):
        """options: [(值, 说明)]，回答编号或值都行。"""
        self.out(q)
        for i, (v, t) in enumerate(options, 1):
            self.out(f"  {i}. {t}{'  ← 默认' if v == default else ''}")
        while True:
            a = self.raw("选哪个（直接回车用默认）：").strip()
            if not a:
                return default
            if a.isdigit() and 1 <= int(a) <= len(options):
                return options[int(a) - 1][0]
            if a in [v for v, _ in options]:
                return a
            self.out("  没认出来，再选一次。")

    def yes(self, q, default=True):
        a = self.raw(f"{q} [{'Y/n' if default else 'y/N'}]：").strip().lower()
        return default if not a else a in ("y", "yes", "是", "好", "要", "1")

    def number(self, q, default, lo, hi):
        while True:
            a = self.text(q, str(default))
            try:
                v = int(float(a))
                if lo <= v <= hi:
                    return v
            except ValueError:
                pass
            self.out(f"  要一个 {lo}～{hi} 之间的数。")
            if self.auto:
                return default


def run(config_dir="opc-config", auto=False, ask_all=False, answers=None, out=print):
    cfg = Config(config_dir)
    A = Asker(auto, answers, out)
    need = (lambda key: ask_all or not cfg.configured(key))
    first = not cfg.exists
    out("=" * 60)
    out(" opcsuperagent 引导配置" + ("（第一次）" if first else "（只问还没配置的项；全部重来用 --all）"))
    out(f" 配置放在：{cfg.dir}")
    out("=" * 60)

    # 1. 你是谁
    if need("owner"):
        cfg.set("owner", A.text("\n你在系统里叫什么（允许名单里的第一个人；网页聊天里你说的话都算这个人说的）", default_owner()))

    # 2. 这台电脑做什么
    if need("role"):
        cfg.set("role", A.choice("\n这台电脑做什么？", list(ROLE_TEXT.items()), "local"))
    role = cfg.get("role")

    # 3. 云端
    if role in ("local", "cloud"):
        if need("server.port"):
            cfg.set("server.port", A.number("\n云端端口", 8790, 1, 65535))
        if role == "cloud" and need("server.host"):
            cfg.set("server.host", A.choice("\n云端监听在哪？", [("127.0.0.1", "只听本机（前面用 nginx 加 HTTPS 时选这个，推荐）"),
                                                             ("0.0.0.0", "所有网卡（直接对外，只建议内网测试）")], "127.0.0.1"))
        if role == "cloud" and need("server.public_url"):
            cfg.set("server.public_url", A.text("\n执行端从哪个地址连这台云端（比如 https://你的域名；先不知道就回车）", ""))
        if need("server.data_dir"):
            cfg.set("server.data_dir", A.text("\n数据（数据库、Spill 文件）放哪", "./opc-data"))
        if need("server.router"):
            cfg.set("server.router", A.choice("\n总管（Router）用什么？", [
                ("remote", "交给执行端，用你电脑上的模型（真的用）"),
                ("mock", "不调模型，按规则模拟（先体验流程，不花额度）")], "remote" if shutil.which("claude") else "mock"))

    # 4. 执行端
    if role in ("local", "agent"):
        found = bool(shutil.which("claude"))
        if need("agent.executor"):
            out("\n检测到 Claude Code 命令行：" + ("有 ✓" if found else "没有（可以先用 mock 体验，装好 claude 再改）"))
            cfg.set("agent.executor", A.choice("执行器用什么？", [("claude", "Claude Code（claude -p，用你自己的账号额度）"),
                                                             ("mock", "mock（不调模型，体验流程）")], "claude" if found else "mock"))
        if need("agent.cwd"):
            while True:
                d = os.path.abspath(os.path.expanduser(A.text("\n执行器在哪个目录里干活（它只在这里读写文件）", os.getcwd())))
                if os.path.isdir(d) or auto:
                    break
                out("  这个目录不存在，换一个。")
            cfg.set("agent.cwd", d)
        if need("agent.slots"):
            cfg.set("agent.slots", A.number("\n这台电脑同时做几件事", 1, 1, 8))
        if need("agent.device"):
            cfg.set("agent.device", A.text("\n这台电脑叫什么（面板上显示）", cfg.device()))
        if role == "agent" and need("server.public_url"):
            cfg.set("server.public_url", A.text("\n云端地址（比如 https://你的域名）", "http://127.0.0.1:8790"))

    # 5. 接活的规矩
    if need("policy.accept_mode"):
        cfg.set("policy.accept_mode", A.choice("\n没人点名你、但可能该做的事（推断候选），怎么处理？", [
            ("off", "不管，只处理明确请求"),
            ("observe", "只记录“本会开工单”，不真开（先观察，推荐）"),
            ("auto", "按规则真的开工单")], "observe"))
    if need("policy.allowed"):
        more = A.text("\n除了你，还有谁可以直接给它派活（名字用逗号隔开，没有就回车）", "")
        cfg.set("policy.allowed", sorted({x.strip() for x in more.replace("，", ",").split(",") if x.strip()} | {cfg.owner()}))
    if need("policy.rules") and cfg.get("policy.accept_mode") != "off":
        if A.yes("\n要不要先放两条示例规则（CI 失败先试修、群里报 bug 要修）？以后可以在 config.json 里改", True):
            cfg.set("policy.rules", EXAMPLE_RULES)

    # 6. 看门狗
    if need("watchdog.run_max_s"):
        if not A.yes(f"\n看门狗用默认设置吗？（跑满 {human(cfg.get('watchdog.run_warn_s'))} 提醒汇报，"
                     f"{human(cfg.get('watchdog.run_max_s'))} 中断重派，最多 {cfg.get('watchdog.max_retries')} 次，之后找你）", True):
            m = A.number("单次执行最长多少分钟", cfg.get("watchdog.run_max_s") // 60, 1, 2880)
            cfg.set("watchdog.run_max_s", m * 60)
            cfg.set("watchdog.run_warn_s", max(10, m * 30))
            cfg.set("watchdog.max_retries", A.number("最多重派几次", 2, 0, 5))
        else:
            cfg.set("watchdog.run_max_s", cfg.get("watchdog.run_max_s"))

    # 7. 口令
    if role in ("local", "cloud"):
        if ask_all or not cfg.secrets.get("OPC_OWNER_TOKEN") or not cfg.secrets.get("OPC_AGENT_TOKEN"):
            cfg.secrets["OPC_OWNER_TOKEN"], cfg.secrets["OPC_AGENT_TOKEN"] = new_token(), new_token()
            out("\n已生成两个口令，存在 secrets.env（只在这台电脑，不要提交、不要发给别人）：")
            out("  OPC_OWNER_TOKEN：你自己用，打开聊天页 / 面板时输入")
            out("  OPC_AGENT_TOKEN：给执行端用" + ("（本机执行端会自动读取）" if role == "local" else "，复制到干活的那台电脑上"))
    elif not cfg.secrets.get("OPC_AGENT_TOKEN") or ask_all:
        t = A.text("\n执行端口令 OPC_AGENT_TOKEN（在云端那台电脑的 opc-config/secrets.env 里）", "")
        if t:
            cfg.secrets["OPC_AGENT_TOKEN"] = t

    cfg.save()
    out("\n" + "=" * 60)
    out(" 配置好了：" + cfg.path)
    for level, msg in problems(cfg):
        out(f"  {'✗' if level == 'error' else '!'} {msg}")
    out(" 接下来：")
    if role == "local":
        out("   python -m opcsuperagent start          # 启动（云端 + 本机执行端）")
        out(f"   浏览器打开 {cfg.server_url()}/       # 聊天；右上角进面板；第一次会让你输入 OPC_OWNER_TOKEN")
    elif role == "cloud":
        out("   python -m opcsuperagent start          # 启动云端")
        out("   在干活的电脑上：python -m opcsuperagent setup（选“只做执行端”），填云端地址和 OPC_AGENT_TOKEN")
    else:
        out("   python -m opcsuperagent start          # 启动执行端，连上云端开始领活")
    out("   python -m opcsuperagent doctor         # 检查环境和配置")
    out("   python -m opcsuperagent token --show   # 看口令")
    out("=" * 60)
    return cfg
