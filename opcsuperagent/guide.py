"""配置向导：面板“全景”里点任意环节，看它现在怎么配、哪里不对，并让 AI 一步步带你配。

  - 每个环节在 NODES 里写清：讲什么、能改哪些设置（字段、类型、范围）、对应说明页哪一章。
  - 改动只有你在面板上点“确认”才生效（apply）；AI 只能提“改动单”（proposal），而且只能提可改字段。
  - 密钥（飞书 App Secret、Verification Token）只能你自己在表单里填：不进 AI 的提示词、不进日志、不回显。
  - AI 就是你电脑上的执行端（总管角色：轻量模型、禁用执行类工具），走 Hub 队列；电脑不在线时表单照样能用。
  - 运行时改的设置存在数据目录：settings.json（普通设置）和 secrets.json（权限 600），重启后接着生效。
"""
import json
import os
import re
import threading
import time

from .channels.feishu import FeishuChannel
from .policy import ACCEPT_MODES, Rule, SourcePolicy
from .remote import RemoteExecutor

SECRET_ENV = {"app_secret": "FEISHU_APP_SECRET", "verification_token": "FEISHU_VERIFICATION_TOKEN"}
PLAIN_ENV = {"app_id": "FEISHU_APP_ID", "owner_open_id": "FEISHU_OWNER_OPEN_ID"}

FEISHU_STEPS = """飞书开发者后台（open.feishu.cn/app）里这个应用要这样设：
1. 事件与回调 → 订阅方式：选“将事件发送至开发者服务器”，请求地址填 {url}/feishu/event，保存（飞书会立刻校验这个地址，这边要先把“启用飞书”打开、App ID/Secret 填好）。
2. 事件与回调 → 加密策略：Encrypt Key 留空；把 Verification Token 复制到这边的表单里。
3. 事件与回调 → 添加事件：im.message.receive_v1（接收消息）。
4. 权限管理：开通“读取用户发给机器人的单聊消息”(im:message.p2p_msg)、“接收群聊中@机器人消息事件”(im:message.group_at_msg)、“以应用的身份发消息”(im:message:send_as_bot)。
5. 应用能力 → 机器人：打开。然后“版本管理与发布”发布一个新版本，权限和事件才生效。
6. 你的 open_id：在飞书里给机器人发一句话，面板会显示发消息人的 open_id 末 8 位；如果以前别的系统用过这个应用，也可以直接沿用那边配置里的 open_id。"""

NODES = {
    "channels": {
        "title": "信道：飞书 · 网页聊天", "anchor": "ch4",
        "explain": "信道把外面的消息变成系统里的一条 Trigger（进来），再把结果回到原来的话题（出去）。网页聊天一直开着；飞书用事件回调接入：私聊机器人、在群里 @机器人 算对着 Agent 说，群里没 @ 的消息默认不收。",
        "fields": [
            {"key": "enabled", "label": "启用飞书", "type": "bool"},
            {"key": "app_id", "label": "App ID", "type": "str", "help": "飞书开发者后台 → 凭证与基础信息"},
            {"key": "app_secret", "label": "App Secret", "type": "secret", "help": "只在这里填，AI 看不到"},
            {"key": "verification_token", "label": "Verification Token", "type": "secret", "help": "事件与回调 → 加密策略；Encrypt Key 留空"},
            {"key": "owner_open_id", "label": "你的飞书 open_id", "type": "str", "help": "这个人在系统里就是你（允许名单里的 owner）"},
        ],
    },
    "policy": {
        "title": "门禁与研判：接单模式 · 允许名单 · 规则", "anchor": "ch3",
        "explain": "只有允许名单里的人说的话算指令；机器人、名单外的人、工单转来的内容都只当资料，包在【资料】里交给模型，不能改授权和范围。第一级门禁按名单和准入表挡掉不该进来的消息；没人明确请求的“推断候选”交给总管对照规则逐条研判。接单模式 off 只处理明确请求，observe 推断只记录“本会开工单”，auto 真的开工单。规则可以标“投机”：后台先做，有价值才交付。",
        "fields": [
            {"key": "accept_mode", "label": "接单模式", "type": "enum", "options": list(ACCEPT_MODES)},
            {"key": "allowed", "label": "允许派活的人", "type": "list", "help": "系统里的名字，一行一个；你（owner）总是在里面。飞书其他人写成“飞书:open_id后8位”"},
            {"key": "rules", "label": "规则", "type": "rules", "help": "每条：id、name、instruction（给总管看的自然语言）、enabled、speculative（投机）"},
            {"key": "max_hops", "label": "跳数上限", "type": "int", "min": 1, "max": 32,
             "help": "工单引出的流转（交回总管等）最多传几层；超过就停下来找你。执行器改不了层数"},
        ],
    },
    "watchdog": {
        "title": "看门狗：外部回路", "anchor": "ch6",
        "explain": "看门狗定时巡检：跑太久先提醒汇报，再久就中断重派，重派用完、连续失败或原地打转就找你；总管一轮卡太久就重来。",
        "fields": [
            {"key": "enabled", "label": "启用", "type": "bool"},
            {"key": "run_warn_s", "label": "跑多久提醒汇报（秒）", "type": "int", "min": 30, "max": 86400},
            {"key": "run_max_s", "label": "跑多久中断重派（秒）", "type": "int", "min": 60, "max": 172800},
            {"key": "max_retries", "label": "最多重派几次", "type": "int", "min": 0, "max": 10},
            {"key": "max_failures", "label": "连续失败几次找你", "type": "int", "min": 1, "max": 20},
            {"key": "remind_after_s", "label": "问题等你多久再提醒（秒）", "type": "int", "min": 300, "max": 604800},
            {"key": "router_timeout_s", "label": "总管一轮最长（秒）", "type": "int", "min": 30, "max": 3600},
        ],
    },
    "router": {"title": "总管（Router）", "anchor": "arch", "fields": [],
               "explain": "总管只读、轻量：每一批消息做五选一（开工单 / 交给已有工单 / 直接回答 / 停 / 忽略）。它的模型跑在你电脑的执行端上（总管角色：轻量模型、禁用执行类工具），所以执行端不在线时新消息会排队。总管用什么模型在执行端那台电脑上配。"},
    "executor": {"title": "执行器与执行端（你的电脑）", "anchor": "ch5", "fields": [],
                 "explain": "真正干活的是你电脑上的执行端：执行器（Claude Code）、工作目录、并发数都只在那台电脑上配（本机说了算，云端改不了它跑什么、去哪个目录）。改法：编辑电脑上 opc-config\\config.json 的 agent.slots / agent.cwd / agent.executor，再双击“安装执行端.bat”重启。"},
    "context": {"title": "工单 · 订阅 · 上下文", "anchor": "ch3", "fields": [],
                "explain": "每件事一个工单，订阅它的话题；话题里的补充直达工单。上下文按 Inline & Spill 组织：短的直接放进提示词，长的存成文件、带下一跳路径（链式召回）。这一步没有可调的设置，看工单详情里的“完整记录”和“来龙去脉”。"},
    "store": {"title": "状态存储", "anchor": "ch5", "fields": [],
              "explain": "工单、话题、决定、看门狗记录都写进 SQLite（服务器 /var/lib/opcsuperagent），重启接着来。没有可调的设置；备份在路线图上。"},
    "needs": {"title": "需要你的事", "anchor": "panel", "fields": [],
              "explain": "等你回答、卡住、失败的工单排最前。直接在概览里回答（等于在话题里回复）或停止。"},
    "security": {"title": "安全与隐私（规划中）", "anchor": "road", "fields": [],
                 "explain": "路线图第 10 步：端侧只认本地策略、凭据不进上下文、人工接管。现在已经做到的：两个口令分开、密钥不进 AI 提示词、登录验证码付款只交给人。"},
}
PANEL_NODE = {"in": "channels", "out": "channels", "gate": "policy", "decide": "policy", "spec": "policy", "router": "router",
              "ticket": "context", "ctx": "context", "exec": "executor", "byom": "executor", "store": "store",
              "needs": "needs", "wd": "watchdog", "sec": "security"}


class Settings:
    """运行时设置：{分组: {键: 值}}。密钥单独一个文件，权限 600。"""

    def __init__(self, data_dir):
        self.path, self.sec_path = os.path.join(data_dir, "settings.json"), os.path.join(data_dir, "secrets.json")
        self.lock = threading.Lock()
        self.data, self.secrets = _load(self.path), _load(self.sec_path)

    def group(self, g):
        return dict(self.data.get(g) or {})

    def secret(self, g, k):
        return (self.secrets.get(g) or {}).get(k, "")

    def update(self, g, values=None, secrets=None):
        with self.lock:
            if values:
                self.data.setdefault(g, {}).update(values)
                _save(self.path, self.data, 0o644)
            if secrets:
                self.secrets.setdefault(g, {}).update(secrets)
                _save(self.sec_path, self.secrets, 0o600)


class Guide:
    def __init__(self, engine, hub, data_dir, owner, public_url=""):
        self.e, self.hub, self.owner, self.url = engine, hub, owner, public_url.rstrip("/")
        self.settings = Settings(data_dir)
        self.lock = threading.Lock()
        self.jobs, self.sessions, self.n = {}, {}, 0
        self.feishu = None
        engine.guide = self
        self.feishu_reload()

    # ---- 飞书：按设置（覆盖环境变量）建 / 换 / 关信道
    def feishu_conf(self):
        s = self.settings.group("feishu")
        c = {k: s.get(k, os.environ.get(env, "")) for k, env in PLAIN_ENV.items()}
        c.update({k: self.settings.secret("feishu", k) or os.environ.get(env, "") for k, env in SECRET_ENV.items()})
        c["enabled"] = bool(s.get("enabled", bool(os.environ.get("FEISHU_APP_ID"))))
        return c

    def feishu_reload(self):
        c = self.feishu_conf()
        old = self.feishu
        if not c["enabled"]:
            self.feishu = None
            with self.e.lock:
                self.e.channels.pop("feishu", None)
            return
        f = FeishuChannel(c["app_id"], c["app_secret"], c["verification_token"], c["owner_open_id"], self.owner)
        if old:
            f.stats, f.seen = old.stats, old.seen
        f.on_trigger = self.e.receive
        with self.e.lock:
            self.e.channels["feishu"] = f
        self.feishu = f

    # ---- 每个环节现在的样子
    def current(self, node):
        if node == "channels":
            c = self.feishu_conf()
            return {k: (bool(c[k]) if k in SECRET_ENV else c[k]) for k in ("enabled", "app_id", "app_secret", "verification_token", "owner_open_id")}
        if node == "policy":
            P = self.e.policy
            return {"accept_mode": P.accept_mode, "allowed": sorted(P.default_allowed), "max_hops": P.max_hops,
                    "rules": [{"id": r.id, "name": r.name, "instruction": r.instruction, "enabled": r.enabled, "speculative": r.speculative} for r in P.rules]}
        if node == "watchdog" and self.e.watchdog:
            return {f["key"]: self.e.watchdog.s.get(f["key"]) for f in NODES["watchdog"]["fields"]}
        return {}

    def status(self, node):
        """这一步的实时情况，人话，一行一条：(级别, 文字)。级别 ok / warn / bad / info。"""
        from . import views
        o = views.overview(self.e)
        out, RM = [], o.get("remote")
        online = [d for d in (RM or {}).get("devices", []) if d["online"]]
        if node == "channels":
            out.append(("ok", "网页聊天：开着"))
            f = self.feishu
            if not f:
                out.append(("warn", "飞书：没启用" + ("" if self.feishu_conf()["app_id"] else "，也还没填 App ID")))
            else:
                v = f.view()
                out.append(("ok" if v["configured"] else "warn", "飞书：已启用，" + ("凭据和 Verification Token 都填了" if v["configured"] else "还缺 " + "、".join(
                    n for n, k in (("App Secret", f.app_secret), ("Verification Token", f.vt), ("App ID", f.app_id)) if not k))))
                out.append(("info", f"回调地址：{self.url or '（云端地址）'}/feishu/event"))
                out.append(("ok" if v["events"] else "info", f"收到事件 {v['events']} 个 · 消息 {v['messages']} 条 · 发出回复 {v['replies']} 条"
                            + (f" · 最近 {_ago(v['last_event'])}" if v["last_event"] else " · 还没收到过飞书事件")))
                if not f.owner_open_id:
                    out.append(("warn", "没填你的 open_id：飞书里所有人都是“飞书:xxxx”，默认不能派活"))
                if v["last_error"]:                      # 之后又成功过（校验通过 / 收到合法事件 / 发出回复），就只是历史记录
                    fresh = time.time() - v["last_error_at"] < 3600 and v["last_error_at"] > max(v["last_ok"], v["last_reply"])
                    out.append(("bad" if fresh else "info", f"{'最近一次问题' if fresh else '之前的问题，后来已经正常'}（{_ago(v['last_error_at'])}）：{v['last_error']}"))
        elif node == "policy":
            G = o["gate"]
            out.append(("info", f"接单模式 {G['accept_mode']} · 规则 {len(G['rules'])} 条 · 策略版本 v{G['policy_version']}"))
            out.append(("info", f"推断候选 {G['inferred_evals']} 个，其中开了工单 {G['inferred_accept']}" + (f"，本会开工单 {G['would_accept']}" if G["would_accept"] else "")))
            for f_ in G["filtered"]:
                out.append(("info", f"门禁挡掉：{f_['text']} {f_['n']} 条"))
            out.append(("info", f"跳数上限 {self.e.policy.max_hops} 层" + (f"，已经熔断 {G['hop_limit']} 次" if G.get("hop_limit") else "")))
            if G.get("hop_limit"):
                out[-1] = ("warn", out[-1][1])
            if G["accept_mode"] == "auto" and not G["rules"]:
                out.append(("warn", "接单模式 auto 但没有规则：推断候选一律不开工单"))
        elif node == "watchdog" and o.get("watchdog"):
            W = o["watchdog"]
            out.append(("ok" if W["enabled"] else "warn", W["describe"]))
            for i in W["recent"][:3]:
                out.append(("info", f"{_ago(i['at'])}：{i['detail']}"))
        elif node in ("router", "executor"):
            if RM is not None:
                out.append(("ok" if online else "bad", f"执行端在线 {len(online)}/{len(RM['devices'])}" + ("：" + "、".join(
                    f"{d['name']}（{d['info'].get('executor') or '?'}，并发 {d['info'].get('slots') or '?'}）" for d in online) if online else "")))
            R, X = o["router"], o["executor"]
            out.append(("info", f"总管 {R['rounds']} 轮，每轮中位 {R['med_sec']} 秒，出错 {R['errors']}") if node == "router" else
                       ("info", f"派工 {X['assignments']} 次，每次中位 {X['med_run_sec']} 秒，出错 {X['errors']}，排队 {X['queued']}"))
        elif node == "store":
            S = o.get("store") or {}
            out.append(("ok" if S.get("on") and not S.get("errors") else "bad", f"SQLite {'在用' if S.get('on') else '没开'}，写入出错 {S.get('errors', 0)} 次"))
        elif node == "needs":
            out.append(("warn" if o["needs"] else "ok", f"{len(o['needs'])} 件需要你" if o["needs"] else "没有需要你的事"))
        for p in o.get("problems") or []:
            out.append(("bad", "系统问题：" + p["what"]))
        return [{"level": a, "text": b} for a, b in out]

    def view(self, node):
        n = NODES.get(PANEL_NODE.get(node, node))
        if not n:
            return None
        nid = PANEL_NODE.get(node, node)
        RM = self.hub.view() if self.hub else None
        return {"id": nid, "title": n["title"], "anchor": n["anchor"], "explain": n["explain"], "fields": n["fields"],
                "current": self.current(nid), "status": self.status(nid), "steps": FEISHU_STEPS.format(url=self.url) if nid == "channels" else "",
                "ai": bool(RM and any(d["online"] for d in RM["devices"])), "history": self.history(nid)}

    def history(self, node, n=8):
        st = getattr(self.e, "store", None)
        rows = st.logs("config", 200) if st else []
        return [r for r in rows if r.get("node") == node][-n:][::-1]

    # ---- 改：只认 NODES 里写了的字段，类型和范围都要对
    def normalize(self, node, changes, allow_secret=True):
        fields = {f["key"]: f for f in NODES[node]["fields"]}
        out, errs = {}, []
        for k, v in (changes or {}).items():
            f = fields.get(k)
            if not f:
                errs.append(f"{k} 不是这一步能改的设置")
                continue
            t = f["type"]
            try:
                if t == "secret":
                    if not allow_secret:
                        continue
                    v = str(v).strip()
                    if not v:
                        continue                                  # 留空 = 不改
                elif t == "bool":
                    v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on", "是", "开")
                elif t == "int":
                    v = int(v)
                    if not f["min"] <= v <= f["max"]:
                        raise ValueError(f"要在 {f['min']}～{f['max']} 之间")
                elif t == "enum":
                    if v not in f["options"]:
                        raise ValueError("只能是 " + " / ".join(f["options"]))
                elif t == "str":
                    v = str(v).strip()[:200]
                elif t == "list":
                    v = [str(x).strip()[:60] for x in (v if isinstance(v, list) else str(v).splitlines()) if str(x).strip()][:50]
                elif t == "rules":
                    rules = []
                    for r in v or []:
                        rid = re.sub(r"[^a-zA-Z0-9_-]", "-", str(r.get("id") or "")).strip("-")[:40]
                        if not rid or not str(r.get("instruction") or "").strip():
                            raise ValueError("每条规则都要有 id 和 instruction")
                        rules.append({"id": rid, "name": str(r.get("name") or rid)[:60], "instruction": str(r["instruction"])[:1000],
                                      "enabled": bool(r.get("enabled", True)), "speculative": bool(r.get("speculative", False))})
                    if len({r["id"] for r in rules}) != len(rules):
                        raise ValueError("规则 id 不能重复")
                    v = rules[:30]
            except (TypeError, ValueError) as ex:
                errs.append(f"{f['label']}：{ex}")
                continue
            out[k] = v
        if node == "watchdog":
            merged = {**self.current("watchdog"), **out}
            if merged.get("run_warn_s") and merged.get("run_max_s") and merged["run_warn_s"] >= merged["run_max_s"]:
                errs.append("提醒汇报的时长要比中断重派短")
        return out, errs

    def apply(self, node, changes, by="owner"):
        node = PANEL_NODE.get(node, node)
        if node not in NODES or not NODES[node]["fields"]:
            return {"ok": False, "errors": ["这一步没有可改的设置"]}
        ch, errs = self.normalize(node, changes)
        if errs:
            return {"ok": False, "errors": errs}
        if not ch:
            return {"ok": False, "errors": ["没有要改的"]}
        if node == "channels":
            plain = {k: v for k, v in ch.items() if k not in SECRET_ENV}
            sec = {k: v for k, v in ch.items() if k in SECRET_ENV}
            self.settings.update("feishu", plain, sec)
            self.feishu_reload()
        elif node == "policy":
            with self.e.lock:
                P = self.e.policy
                kw = {}
                if "accept_mode" in ch:
                    kw["accept_mode"] = ch["accept_mode"]
                if "allowed" in ch:
                    P.default_allowed = set(ch["allowed"]) | {self.owner}
                    for name, sp in P.sources.items():
                        sp.allowed = set(P.default_allowed)
                if "rules" in ch:
                    P.rules = [Rule(r["id"], r["name"], r["instruction"], r["enabled"], r["speculative"]) for r in ch["rules"]]
                if "max_hops" in ch:
                    kw["max_hops"] = ch["max_hops"]
                P.changed(**kw)                                     # 升版本号：引擎下次落库时存下来
        elif node == "watchdog":
            w = self.e.watchdog
            w.s.update(ch)
            st = getattr(self.e, "store", None)
            if st:
                st.write(kv=[("watchdog", w._state())])
        shown = {k: ("（已更新）" if k in SECRET_ENV else v) for k, v in ch.items()}
        st = getattr(self.e, "store", None)
        if st:
            st.write(logs=[("config", {"at": time.time(), "node": node, "by": by, "changes": shown})])
        return {"ok": True, "applied": shown, "view": self.view(node)}

    def test(self, node):
        node = PANEL_NODE.get(node, node)
        if node == "channels":
            if not self.feishu:
                return {"ok": False, "text": "飞书还没启用"}
            return self.feishu.check()
        return {"ok": False, "text": "这一步没有连接测试"}

    # ---- 问 AI：交给执行端（总管角色），结果是 {reply, proposal}
    def ask(self, node, text, reset=False):
        node = PANEL_NODE.get(node, node)
        if node not in NODES:
            return {"ok": False, "error": "没有这个环节"}
        if not self.hub:
            return {"ok": False, "error": "这台云端没有执行端接口"}
        v = self.view(node)
        if not v["ai"]:
            return {"ok": False, "error": "执行端不在线：AI 引导要用你电脑上的 Claude。表单照样能用。"}
        if reset:
            self.sessions.pop(node, None)
        session = self.sessions.get(node)
        prompt = self.prompt(node, v, text, first=not session)
        run = RemoteExecutor(self.hub).start(prompt, session, "router")
        with self.lock:
            self.n += 1
            jid = self.n
            self.jobs[jid] = {"run": run, "node": node, "at": time.time()}
            for k in [k for k, j in self.jobs.items() if time.time() - j["at"] > 3600]:
                self.jobs.pop(k, None)
        return {"ok": True, "job": jid}

    def job(self, jid):
        j = self.jobs.get(int(jid))
        if not j:
            return {"done": True, "error": "找不到这次对话（可能云端重启过），再问一次"}
        r = j["run"]
        if not r.done.is_set():
            return {"done": False, "waited": round(time.time() - j["at"])}
        res = r.result
        if res is None or res.error:
            return {"done": True, "error": (res.error if res else "没有结果")[:500]}
        if res.session:
            self.sessions[j["node"]] = res.session
        reply, proposal = _parse_answer(res.text)
        prop, errs = self.normalize(j["node"], proposal or {}, allow_secret=False) if proposal else ({}, [])
        cur = self.current(j["node"])
        prop = {k: v for k, v in prop.items() if cur.get(k) != v}       # 跟现在一样的不算改动
        return {"done": True, "reply": reply, "proposal": prop or None, "proposal_errors": errs}

    def prompt(self, node, v, text, first=True):
        fields = [{k: f[k] for k in f if k in ("key", "label", "type", "options", "min", "max", "help")} for f in v["fields"] if f["type"] != "secret"]
        secrets = [f["label"] for f in v["fields"] if f["type"] == "secret"]
        state = {"当前设置（密钥只显示填没填）": v["current"], "实时情况": [s["text"] for s in v["status"]]}
        head = ("" if not first else
                f"你是 opcsuperagent 的配置向导，在面板里帮用户配置系统的一个环节。用中文、简短、一次只问一个问题；要用户去别的后台操作时给出具体到按钮的步骤。\n\n"
                f"环节：{v['title']}\n说明：{v['explain']}\n"
                + (f"\n参考步骤：\n{v['steps']}\n" if v["steps"] else "")
                + f"\n你能提议修改的字段（JSON）：{json.dumps(fields, ensure_ascii=False)}\n"
                + (f"密钥字段（{('、'.join(secrets))}）只能用户自己在表单里填：不要索要、不要让用户发给你，提醒他填在表单里。\n" if secrets else "")
                + ("这一步没有可改的设置：只讲解、诊断、告诉用户该去哪里改。\n" if not v["fields"] else "")
                + "\n每次只输出一个 JSON 对象，不要别的文字：{\"reply\": \"给用户看的话\", \"proposal\": {要改的字段: 新值} 或 null}。"
                  "proposal 只放用户已经同意、或明确要求的改动；用户在面板上点确认才会生效。\n")
        return head + f"\n{json.dumps(state, ensure_ascii=False)}\n\n用户：{text}"


def _parse_answer(text):
    t = (text or "").strip()
    m = re.search(r"\{.*\}", t, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            if isinstance(d, dict) and "reply" in d:
                p = d.get("proposal")
                return str(d["reply"]), p if isinstance(p, dict) else None
        except ValueError:
            pass
    return t, None


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path, data, mode):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _ago(t):
    s = int(time.time() - t)
    return f"{s} 秒前" if s < 60 else f"{s // 60} 分钟前" if s < 3600 else f"{s // 3600} 小时前" if s < 86400 else f"{s // 86400} 天前"
