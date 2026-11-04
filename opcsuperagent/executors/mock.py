"""Mock 执行器：不调用模型，用简单规则模拟总管的研判和执行器的工作，用来验证架构。"""
import json
import re
import threading
import time
import uuid

from .base import Executor, Result, Run


class MockExecutor(Executor):
    """work_seconds / think_seconds 可以是数字，也可以是 (最少, 最多) 随机区间；chance 给模拟流量用：偶尔卡住 / 失败。"""

    def __init__(self, work_seconds=1.0, think_seconds=0.3, chance=None):
        self.work_seconds, self.think_seconds, self.chance = work_seconds, think_seconds, chance or {}

    @staticmethod
    def _dur(x):
        import random
        return random.uniform(*x) if isinstance(x, (tuple, list)) else x

    @staticmethod
    def _infer(key, s, new, rules):
        """推断候选：逐条规则研判。规则说明里【词1/词2】是触发词，没写就用规则名。"""
        ra = []
        for rid, name, ins in rules:
            words = [w for grp in re.findall(r"【(.+?)】", ins) for w in grp.split("/")] or [name]
            hit = [w for w in words if w and w in s]
            ra.append({"rule_id": rid, "matched": bool(hit), "reason": f"出现“{hit[0]}”" if hit else "没有相关内容"})
        if not any(x["matched"] for x in ra):
            return {"thread": key, "outcome": "ignore", "reason": "没有规则命中", "rule_assessments": ra}
        settled = not any(w in s for w in ("要不要", "讨论", "还是", "？", "?"))
        d = {"thread": key, "outcome": "accept" if settled else "ignore", "title": new[0][:10], "scope": s,
             "acknowledgement": f"好，{new[0][:20]}", "rule_assessments": ra,
             "direction": {"in_scope": True, "change_requested": True, "settled": settled}, "intent_evidence": new[0][:60]}
        if not settled:
            d["reason"] = "方向还没定"
        return d

    def run(self, prompt, session=None, role="worker"):
        sid = session or uuid.uuid4().hex[:8]
        if role == "router":
            time.sleep(self._dur(self.think_seconds))
            board = prompt.split("工单看板：", 1)[1].split("\n话题 ", 1)[0].strip()
            rules = re.findall(r"^- (\S+?)「(.+?)」：(.*)$", prompt.split("已启用的规则：", 1)[1].split("\n\n", 1)[0], re.M) if "已启用的规则：" in prompt else []
            out = []
            for blk in prompt.split("\n话题 ")[1:]:
                head = blk.split("\n", 1)[0]
                key, inferred = head.split("【", 1)[0].rstrip("："), "【推断候选】" in head
                new = [re.sub(r"^#\d+ \[[^\]]+\] [^：]+：", "", x.strip()) for x in blk.split("新消息：", 1)[1].splitlines() if x.strip().startswith("#")]
                s = " ".join(new)
                if inferred:
                    out.append(self._infer(key, s, new, rules))
                    continue
                m = re.search(r"#(\d+)", s) or re.search(r"（这个话题上的工单）工单 #(\d+)", blk)
                if any(w in s for w in ("怎么样", "进度", "在做什么")):
                    out.append({"thread": key, "outcome": "answer", "text": "现在：" + board.replace("\n", "；")})
                elif m and any(w in s for w in ("算了", "别做", "不做")):
                    out.append({"thread": key, "outcome": "stop", "ticket": int(m.group(1))})
                elif m and "交回的" not in blk:
                    out.append({"thread": key, "outcome": "attach", "ticket": int(m.group(1)), "note": s})
                elif any(w in s for w in ("谢谢", "好的")):
                    out.append({"thread": key, "outcome": "ignore", "reason": "致谢"})
                else:
                    out.append({"thread": key, "outcome": "accept", "title": new[0][:10], "scope": s, "acknowledgement": f"好，{new[0][:20]}"})
            return Result(json.dumps({"decisions": out}, ensure_ascii=False), sid)
        return self.start(prompt, session, role).wait()

    supports_deliver = True

    def start(self, prompt, session=None, role="worker"):
        """Worker 支持全双工：跑的过程中可以送入新消息（会多做一会儿，结果里带上），可以随时叫停。"""
        if role == "router":
            return super().start(prompt, session, role)
        sid, dur, r = session or uuid.uuid4().hex[:8], self._dur(self.work_seconds), _MockRun()
        if "很慢" in prompt:                         # 演示看门狗：这类活会跑很久
            dur *= 30

        def go():
            end = time.time() + dur
            while time.time() < end and not r.cancelled:
                time.sleep(0.02)
                with r.lock:
                    end, r.extend = end + r.extend * dur, 0
            r.finish(self._work(prompt + "".join(f"\n- 人：{x}" for x in r.delivered), sid))
        threading.Thread(target=go, daemon=True).start()
        return r

    def _work(self, prompt, sid):
        title = re.search(r"「(.+?)」", prompt).group(1)
        import random
        r = random.random()
        if r < self.chance.get("blocked", 0):
            return Result(json.dumps({"report": "blocked", "summary": "缺少数据源的访问权限，试过重新读取"}, ensure_ascii=False), sid)
        if r < self.chance.get("blocked", 0) + self.chance.get("failed", 0):
            return Result(json.dumps({"report": "failed", "summary": "脚本运行报错，已附日志"}, ensure_ascii=False), sid)
        lines = [re.sub(r"【/?资料[^】]*】", "", x).replace("- 资料：", "- 人：", 1)          # 资料（机器人 / 名单外引出这件事的消息）也要读，只是不当指令
                 for x in prompt.splitlines() if x.startswith("- 人：") or x.startswith("- 资料：")]
        said = [x.split("：", 2)[-1] for x in lines]
        extra = {}
        follow = re.findall(r"关注话题 (\S+)", " ".join(said))
        unrelated = re.findall(r"退订话题 (\S+)", " ".join(said))
        handback = [re.match(r"- 人：#(\d+)", x).group(1) for x, t in zip(lines, said) if "另一件事" in t and "同一个工单的后续" in prompt]
        if follow or unrelated or handback:
            extra = {"follow": follow, "unrelated": unrelated, "handback": handback, "handback_reason": "这是另一件事，不在本工单范围"}
        if handback and len(handback) == len(said):
            return Result(json.dumps({"report": "waiting", "summary": "交回了不相关的消息", **extra}, ensure_ascii=False), sid)
        if "投机执行" in prompt:                     # 后台先试：无法复现就安静丢弃
            if any("无法复现" in x for x in said):
                return Result(json.dumps({"report": "dropped", "summary": "复现不了，丢弃", "deliver": False}, ensure_ascii=False), sid)
            return Result(json.dumps({"report": "ready", "summary": "找到修法", "deliver": True,
                                      "result": f"{title}：复现了，修法已备好（依据：{'；'.join(said)}）"}, ensure_ascii=False), sid)
        if any("登录" in x for x in said):
            return Result(json.dumps({"report": "waiting", "summary": "等人登录", "question": "需要你先在浏览器里登录，登好了回复我一声", **extra}, ensure_ascii=False), sid)
        if any(w in x for x in said for w in ("不用做了", "别做了")):   # 跑到一半被叫停：自己收手
            return Result(json.dumps({"report": "dropped", "summary": "人说不用做了"}, ensure_ascii=False), sid)
        links = [f"https://example.com/pr/{sid}"] if any("PR" in x for x in said) else []
        detail = "依据：\n" + "\n".join(f"- {x}" for x in said) + "\n\n过程：读需求 → 取数据 → 计算 → 自查。\n验证：抽查 3 条，和原始数据一致。"
        return Result(json.dumps({"report": "ready", "summary": "完成", "result": f"{title}：做好了（依据：{'；'.join(said)}）",
                                  "detail": detail, "links": links, **extra}, ensure_ascii=False), sid)


class _MockRun(Run):
    def __init__(self):
        super().__init__()
        self.lock, self.extend = threading.Lock(), 0

    def deliver(self, text):
        if self.done.is_set() or self.cancelled:
            return False
        with self.lock:
            self.delivered.append(text)
            self.extend += 0.3            # 新消息让它多做一会儿
        return True
