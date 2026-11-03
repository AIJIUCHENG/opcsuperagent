"""Watchdog（文章 §6）：系统外面的控制回路。

引擎（总管 + 执行器）自己判断不了“我是不是卡住了”——在跑的模型会一直觉得自己快好了。
所以另起一个回路，用自己的时钟、只读引擎对外的状态，按探针发现问题，再用引擎开放的几个窄动作去纠正：

  探针（看什么）                        逐级动作（怎么办）
  执行跑太久                            先提醒它汇报 → 再中断、带说明重派（最多 N 次）→ 找人
  原地打转（汇报一样 / 派了很多轮没结果） 找人
  连续失败                              找人
  总管这一轮卡住                        中断这一轮，消息放回队列重来
  等人回答太久                          再提醒一次（只一次）

默认安静：每个动作对同一个工单只做一次（重派按次数），所有动作记进“看门狗记录”，面板和工单详情里都看得到。
一句话修正：人说“看门狗：超时改成 1 小时”“看门狗：#3 别再重试了”，程序解析成设置改动（有白名单和范围），
可以接一个模型来理解更自由的说法，但模型只能产出改动建议，改不改、改到多少由程序校验。"""
import json
import re
import threading
import time
from collections import deque

DEFAULTS = {
    "enabled": True,
    "interval_s": 5,            # 多久巡检一次
    "run_warn_s": 20 * 60,      # 一次执行跑这么久：提醒它汇报
    "run_max_s": 40 * 60,       # 跑这么久：中断、带说明重派
    "max_retries": 2,           # 最多重派几次，之后找人
    "spin_rounds": 6,           # 派了这么多轮还没结果：算原地打转
    "same_reports": 3,          # 连续几次汇报一模一样：算原地打转
    "max_failures": 3,          # 连续失败几次：找人
    "remind_after_s": 4 * 3600,  # 问了人这么久没回：再提醒一次
    "router_timeout_s": 180,    # 总管一轮超过这么久：中断重来
}
LIMITS = {                      # 一句话修正能改到的范围（程序校验，模型说了不算）
    "interval_s": (1, 600), "run_warn_s": (10, 86400), "run_max_s": (20, 172800), "max_retries": (0, 5),
    "spin_rounds": (2, 50), "same_reports": (2, 20), "max_failures": (1, 20), "remind_after_s": (60, 7 * 86400),
    "router_timeout_s": (10, 3600),
}
NAMES = {"run_warn_s": "提醒汇报的时长", "run_max_s": "单次执行最长", "max_retries": "最多重派次数", "spin_rounds": "原地打转的轮数",
         "same_reports": "相同汇报次数", "max_failures": "连续失败次数", "remind_after_s": "再提醒的等待时长",
         "router_timeout_s": "总管一轮最长", "interval_s": "巡检间隔", "enabled": "看门狗"}
TICKET_MODES = ("no_retry", "ignore", "normal")   # 单个工单：不重派（到点直接找人）/ 不管它 / 恢复默认
PREFIX = re.compile(r"^\s*(看门狗|watchdog|/watchdog)\s*[:：,，]?\s*", re.I)


def human(sec):
    sec = int(sec)
    return f"{sec // 3600} 小时" if sec >= 3600 and sec % 3600 == 0 else f"{sec // 60} 分钟" if sec >= 60 and sec % 60 == 0 else f"{sec} 秒"


class Watchdog:
    def __init__(self, engine, settings=None, llm=None, clock=time.time):
        self.e, self.llm, self.clock = engine, llm, clock
        self.s = dict(DEFAULTS, **(settings or {}))
        self.overrides = {}                          # 工单 id -> no_retry | ignore
        self.done = set()                            # 已经做过的一次性动作：(工单 id, 动作, 派工 id)
        self.retries = {}                            # 工单 id -> 已重派次数
        self.incidents = deque(maxlen=2000)
        self.last_check = None
        self.stopped = threading.Event()
        st = getattr(engine, "store", None)
        if st:
            saved = st.get("watchdog") or {}
            self.s.update(saved.get("settings") or {})
            self.overrides.update({int(k): v for k, v in (saved.get("overrides") or {}).items()})
            self.retries.update({int(k): v for k, v in (saved.get("retries") or {}).items()})
            self.done.update(tuple(x) for x in saved.get("done") or [])
            self.incidents.extend(st.logs("watchdog", 2000))
        engine.watchdog = self                       # 让引擎把“看门狗：…”这句话转过来、面板能看到它

    # ------------------------------------------------------------------ 回路
    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()
        return self

    def _loop(self):
        while not self.stopped.is_set():
            try:
                self.check()
            except Exception as ex:                  # 看门狗自己出错不能影响系统
                self._log(None, "watchdog_error", "error", f"{type(ex).__name__}: {ex}")
            self.stopped.wait(self.s["interval_s"])

    def _log(self, tid, probe, action, detail):
        inc = {"at": self.clock(), "ticket": tid, "probe": probe, "action": action, "detail": detail}
        self.incidents.append(inc)
        st = getattr(self.e, "store", None)
        if st:
            st.write(logs=[("watchdog", inc)], kv=[("watchdog", self._state())])
        return inc

    def _state(self):
        return {"settings": self.s, "overrides": {str(k): v for k, v in self.overrides.items()},
                "retries": {str(k): v for k, v in self.retries.items()}, "done": [list(x) for x in list(self.done)[-5000:]]}

    def _once(self, key):
        if key in self.done:
            return False
        self.done.add(key)
        return True

    def check(self):
        """巡检一次。只读引擎状态（拿锁拷一份），再逐个用窄动作纠正。"""
        self.last_check = now = self.clock()
        if not self.s["enabled"]:
            return []
        e, S = self.e, self.s
        acts = []
        with e.lock:
            started = e.router_started
            view = []
            for k in e.tickets.values():
                if k.ended or self.overrides.get(k.id) == "ignore":
                    continue
                run_a = e.runs.get(k.id, (None, None))[1]
                view.append((k.id, run_a.id if run_a else None, run_a.started_at if run_a else None, list(k.assignments),
                             list(k.reports), k.hold))
        # 总管这一轮卡住
        if started and now - started > S["router_timeout_s"] and e.abort_router_round():
            acts.append(self._log(None, "router_stuck", "abort_round", f"总管这一轮跑了 {human(now - started)}，中断重来，消息放回队列"))
        for tid, aid, t0, asg, reps, hold in view:
            last = reps[-1] if reps else None
            if hold:                                 # 已经找了人：等人回话，别的不管
                continue
            # 等人回答太久：再提醒一次
            if last and last.question and now - last.at > S["remind_after_s"] and self._once((tid, "remind", len(reps))):
                if e.remind(tid):
                    acts.append(self._log(tid, "waiting_person", "remind", f"问题等了 {human(now - last.at)} 没人回，提醒了一次"))
                continue
            # 连续失败
            fails = 0
            for a in reversed(asg):
                if a.state == "running":
                    continue
                if a.error and a.state != "cancelled":
                    fails += 1
                else:
                    break
            if fails >= S["max_failures"] and self._once((tid, "failures", len(asg))):
                if e.escalate(tid, f"看门狗：执行连续失败 {fails} 次，最近一次：{asg[-1].error}",
                              f"连续失败了 {fails} 次（{(asg[-1].error or '')[:60]}），要换个做法、补条件，还是先放下？"):
                    acts.append(self._log(tid, "failures", "escalate", f"连续失败 {fails} 次，找人"))
                continue
            # 原地打转：派了很多轮没结果，或者连续几次汇报一模一样
            sums = [r.summary for r in reps[-S["same_reports"]:]]
            same = len(sums) >= S["same_reports"] and len(set(sums)) == 1 and not any(r.kind == "ready" for r in reps[-S["same_reports"]:])
            no_result = len(asg) >= S["spin_rounds"] and not any(r.kind == "ready" for r in reps)
            if (same or no_result) and self._once((tid, "spin", len(asg))):
                why = f"连续 {len(sums)} 次汇报都是“{sums[-1]}”" if same else f"派了 {len(asg)} 轮还没有结果"
                if e.escalate(tid, f"看门狗：{why}", f"这件事好像在原地打转（{why}）。要不要补充一下要求，或者先放下？"):
                    acts.append(self._log(tid, "spin", "escalate", why))
                continue
            # 执行跑太久：提醒 → 重派 → 找人
            if aid and t0:
                ran = now - t0
                if ran > S["run_max_s"]:
                    n = self.retries.get(tid, 0)
                    if self.overrides.get(tid) != "no_retry" and n < S["max_retries"]:
                        if self._once((tid, "restart", aid)) and e.restart(tid, f"（看门狗：上一次执行跑了 {human(ran)} 没有结果，被中断了。"
                                                                              "先看看做到哪一步，换个更直接的做法接着做，做不了就说明原因。）"):
                            self.retries[tid] = n + 1
                            acts.append(self._log(tid, "long_run", "restart", f"跑了 {human(ran)}，中断重派（第 {n + 1} 次）"))
                    elif self._once((tid, "giveup", aid)):
                        if e.escalate(tid, f"看门狗：执行跑了 {human(ran)}，已重派 {n} 次",
                                      f"这件事跑了 {human(ran)} 还没结果{f'，重派过 {n} 次' if n else ''}。要继续等、换个做法，还是先放下？"):
                            acts.append(self._log(tid, "long_run", "escalate", f"跑了 {human(ran)}，不再重派，找人"))
                elif ran > S["run_warn_s"] and self._once((tid, "nudge", aid)):
                    ok = e.nudge(tid, f"（看门狗：你已经跑了 {human(ran)}。先用一两句话汇报做到哪一步、还差什么；做不下去就直接说明原因。）")
                    acts.append(self._log(tid, "long_run", "nudge" if ok else "nudge_skipped",
                                          f"跑了 {human(ran)}，{'提醒它汇报' if ok else '执行器不支持中途送入，到点直接重派'}"))
        return acts

    # ------------------------------------------------------------------ 一句话修正
    def is_command(self, text):
        return bool(PREFIX.match(text or ""))

    def correct(self, text, actor="JIUCHENG"):
        """“看门狗：超时改成 1 小时” → 改设置。返回给人看的一句话。"""
        body = PREFIX.sub("", text or "").strip()
        patch = self._parse_llm(body) if self.llm else None
        if not patch:
            patch = parse_correction(body)
        if not patch:
            return ("没看懂要改什么。可以这样说：看门狗：单次执行最长 1 小时 / 提醒汇报 20 分钟 / 最多重派 1 次 / "
                    "#3 别再重试了 / #3 不用管 / 暂停 / 恢复 / 现在的设置")
        if patch.get("show"):
            return self.describe()
        done = []
        for k, v in (patch.get("set") or {}).items():
            if k == "enabled" and isinstance(v, bool):
                self.s[k] = v
                done.append("看门狗" + ("恢复了" if v else "暂停了"))
            elif k in LIMITS and isinstance(v, (int, float)):
                lo, hi = LIMITS[k]
                v2 = int(min(max(v, lo), hi))
                self.s[k] = v2
                shown = human(v2) if k.endswith("_s") else str(v2)
                done.append(f"{NAMES[k]}改成 {shown}" + ("（超出范围，已调整）" if v2 != v else ""))
        if self.s["run_warn_s"] >= self.s["run_max_s"]:          # 提醒必须早于重派
            self.s["run_warn_s"] = max(10, self.s["run_max_s"] // 2)
            done.append(f"提醒汇报的时长同步改成 {human(self.s['run_warn_s'])}")
        for tid, mode in (patch.get("ticket") or {}).items():
            tid = int(tid)
            if mode in TICKET_MODES and tid in self.e.tickets:
                if mode == "normal":
                    self.overrides.pop(tid, None)
                else:
                    self.overrides[tid] = mode
                done.append(f"工单 #{tid}：" + {"no_retry": "不再重派，到点直接找你", "ignore": "看门狗不再管它", "normal": "恢复默认"}[mode])
        if not done:
            return "没有可以改的（数值不对或工单不存在）。"
        self._log(None, "correction", "set", f"{actor}：{body} → " + "；".join(done))
        return "好，" + "；".join(done) + "。"

    def _parse_llm(self, body):
        """可选：让模型把自由的说法翻成改动建议（JSON），程序再校验。"""
        prompt = ("把下面这句对“看门狗”的修正翻译成 JSON，只能用这些字段：set 里的 " + ", ".join(list(LIMITS) + ["enabled"]) +
                  "（时长一律换算成秒）；ticket 里 {工单号: no_retry|ignore|normal}；看设置用 {\"show\": true}。看不懂就输出 {}。\n"
                  f"现在的设置：{json.dumps(self.s, ensure_ascii=False)}\n这句话：{body}\n只输出 JSON。")
        try:
            obj = self.llm.run(prompt, role="router").json() or {}
        except Exception:
            return None
        return obj if isinstance(obj, dict) and (obj.get("set") or obj.get("ticket") or obj.get("show")) else None

    def describe(self):
        S = self.s
        ov = "；".join(f"#{k} {'不重派' if v == 'no_retry' else '不管'}" for k, v in sorted(self.overrides.items()))
        return (f"看门狗{'在岗' if S['enabled'] else '暂停中'}：跑满 {human(S['run_warn_s'])} 提醒汇报，{human(S['run_max_s'])} 中断重派"
                f"（最多 {S['max_retries']} 次），连续失败 {S['max_failures']} 次或原地打转找你，问题等 {human(S['remind_after_s'])} 再提醒一次，"
                f"总管一轮超过 {human(S['router_timeout_s'])} 重来。" + (f"单独设置：{ov}。" if ov else ""))

    def view(self, hours=24):
        since = self.clock() - hours * 3600
        inc = [i for i in self.incidents if i["at"] >= since and i["probe"] != "correction"]
        by = {}
        for i in inc:
            by[i["action"]] = by.get(i["action"], 0) + 1
        return {"enabled": self.s["enabled"], "last_check": self.last_check, "settings": self.s, "describe": self.describe(),
                "overrides": {str(k): v for k, v in self.overrides.items()}, "by_action": by,
                "recent": list(reversed([i for i in self.incidents if i["at"] >= since]))[:30]}

    def for_ticket(self, tid):
        return [i for i in self.incidents if i["ticket"] == tid]


UNIT = {"秒": 1, "s": 1, "分钟": 60, "分": 60, "min": 60, "小时": 3600, "钟头": 3600, "h": 3600, "天": 86400}
CN = {"半": 0.5, "一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "八": 8, "十": 10}


def _dur(text):
    m = re.search(r"(\d+(?:\.\d+)?|半|一|两|二|三|四|五|六|八|十)\s*个?\s*(秒|分钟|分|min|小时|钟头|h|天|s)", text)
    if not m:
        return None
    n = float(m.group(1)) if m.group(1)[0].isdigit() else CN[m.group(1)]
    return int(n * UNIT[m.group(2)])


def parse_correction(body):
    """不靠模型的解析：常见说法用规则认。返回 {"set": {...}, "ticket": {...}} 或 {"show": True} 或 None。"""
    b = body.strip()
    if re.search(r"(现在|当前).*(设置|规则)|怎么设|看看设置", b):
        return {"show": True}
    out = {"set": {}, "ticket": {}}
    for m in re.finditer(r"#(\d+)[^#]*", b):
        seg = m.group(0)
        if re.search(r"别再?重试|不要重试|不用重试|别重派|不要重派", seg):
            out["ticket"][int(m.group(1))] = "no_retry"
        elif re.search(r"不用管|别管|不要管|忽略", seg):
            out["ticket"][int(m.group(1))] = "ignore"
        elif re.search(r"恢复|正常", seg):
            out["ticket"][int(m.group(1))] = "normal"
    rest = re.sub(r"#\d+[^#]*", "", b) if out["ticket"] else b
    if re.search(r"^(暂停|关掉|关闭|停一下|先别管)", rest):
        out["set"]["enabled"] = False
    elif re.search(r"^(恢复|打开|开启|继续)", rest):
        out["set"]["enabled"] = True
    d = _dur(rest)
    if d:
        if re.search(r"提醒.*汇报|汇报", rest):
            out["set"]["run_warn_s"] = d
        elif re.search(r"再提醒|没回|没人回|等我", rest):
            out["set"]["remind_after_s"] = d
        elif re.search(r"总管", rest):
            out["set"]["router_timeout_s"] = d
        elif re.search(r"巡检", rest):
            out["set"]["interval_s"] = d
        elif re.search(r"超时|最长|跑多久|跑太久|重派|重启", rest):
            out["set"]["run_max_s"] = d
    m = re.search(r"(?:重试|重派)\s*(\d+)\s*次|最多\s*(\d+)\s*次", rest)
    if m:
        out["set"]["max_retries"] = int(m.group(1) or m.group(2))
    elif re.search(r"别重试|不要重试|不重派", rest):
        out["set"]["max_retries"] = 0
    m = re.search(r"失败\s*(\d+)\s*次", rest)
    if m:
        out["set"]["max_failures"] = int(m.group(1))
    return out if (out["set"] or out["ticket"]) else None
