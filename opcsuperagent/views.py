"""面板的数据视图。按原型 docs/005-panel.md 的三个问题组织：
1. 现在有需要我的事吗？  2. 系统健康吗、在做对的事吗？  3. 一件事的来龙去脉（话题 → 评估 → 工单 → 派工 → 汇报）。
规矩：数字等于它所链接的列表的长度；状态之间不互相矛盾；健康时不额外占地方。"""
import statistics
import time

from .policy import REASON_TEXT

STAGE_TEXT = {
    "person/answer": "等你回答", "person/blocked": "卡住了，等你", "person/failed": "失败了，等你",
    "working": "执行中", "working/queued": "排队中", "idle": "等后续消息",
}
ENDED_TEXT = {"completed": "已完成", "dropped": "无需处理", "stopped": "你叫停了", "discarded": "投机：没价值，安静丢弃"}
OUTCOME_TEXT = {"accept": "开工单", "attach": "交给已有工单", "answer": "直接回答", "stop": "停工单", "ignore": "忽略"}
FINAL_TEXT = {"fanout": "直达工单", "filtered": "门禁过滤", "queued": "等待评估", "command": "看门狗修正", **{k: f"评估：{v}" for k, v in OUTCOME_TEXT.items()}}


def _med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 1) if xs else None


def _p90(xs):
    xs = sorted(x for x in xs if x is not None)
    return round(xs[min(len(xs) - 1, int(len(xs) * .9))], 1) if xs else None


def stage_of(e, k):
    st = k.stage(k.id in e.running and any(a.state == "running" for a in k.assignments))
    return st, (ENDED_TEXT.get(k.ended["outcome"], "已结束") if st == "ended" else STAGE_TEXT.get(st, st))


def final_dispositions(e):
    """每条 Trigger 最后的去向（queued 之后有 decided 就以 decided 为准）。"""
    out = {}
    for d in e.dispositions:
        out[d["trigger"]] = d
    return out


def ticket_row(e, k):
    st, text = stage_of(e, k)
    r = k.latest
    return {"id": k.id, "title": k.title, "stage": st, "stage_text": text, "requester": k.mandate.requester,
            "created": k.created, "ended": k.ended, "summary": (r.summary if r else ""), "question": (r.question if r else ""),
            "rounds": len(k.assignments), "strength": k.mandate.strength, "rules": list(k.mandate.rules),
            "speculative": k.mandate.speculative, "channel": k.channel,
            "midrun": sum(len(a.delivered) for a in k.assignments),
            "threads": sorted(th.key for th in e.threads.values() if k.id in th.subscribers),
            "subs": {th.key: th.subscribers[k.id] for th in e.threads.values() if k.id in th.subscribers}}


def overview(e, hours=24):
    now, since = time.time(), time.time() - hours * 3600
    with e.lock:
        tickets = list(e.tickets.values())
        rows = [ticket_row(e, k) for k in tickets]
        needs = sorted([r for r in rows if r["stage"].startswith("person/")], key=lambda r: r["created"])
        # 消息去向
        fin = [d for d in final_dispositions(e).values() if e.triggers[d["trigger"]].at >= since]
        flow = {}
        for d in fin:
            key = d["outcome"] if d["what"] == "decided" else d["what"]
            flow[key] = flow.get(key, 0) + 1
        # 总管
        rds = [r for r in e.rounds if r["at"] >= since]
        trig_in_rounds = sum(r["triggers"] for r in rds)
        router = {"rounds": len(rds), "triggers": trig_in_rounds,
                  "avg_batch": round(trig_in_rounds / len(rds), 2) if rds else None,
                  "max_batch": max((r["triggers"] for r in rds), default=None),
                  "med_sec": _med([r["sec"] for r in rds]), "p90_sec": _p90([r["sec"] for r in rds]),
                  "errors": sum(1 for r in rds if r["error"])}
        # 工单
        created = [k for k in tickets if k.created >= since]
        ended = [k for k in tickets if k.ended and k.ended["at"] >= since]
        work = {"created": len(created), "open": sum(1 for k in tickets if not k.ended),
                **{f"ended_{o}": sum(1 for k in ended if k.ended["outcome"] == o) for o in ENDED_TEXT}}
        # 执行器
        asg = [a for k in tickets for a in k.assignments if (a.started_at or 0) >= since]
        active = sum(1 for k in tickets for a in k.assignments if a.state == "running")
        waiting = dict(e.slot_wait)                           # 等执行器槽位的工单
        longest = max((now - t for t in waiting.values()), default=0)
        executor = {"slots": e.max_workers, "busy": active, "queued": len(waiting), "assignments": len(asg), "longest_wait_sec": round(longest, 1),
                    "med_run_sec": _med([(a.ended_at - a.started_at) for a in asg if a.ended_at]),
                    "med_wait_sec": _med([(a.started_at - a.queued_at) for a in asg if a.started_at]),
                    "errors": sum(1 for a in asg if a.error and a.state != "cancelled"),
                    "midrun": sum(len(a.delivered) for a in asg), "cancelled": sum(1 for a in asg if a.state == "cancelled"),
                    "duplex": bool(getattr(e.worker_exec, "supports_deliver", False))}
        # 信道（§4.2）：每个来源的话题数、回复数（按用途），以及它的风格
        chans = []
        for src, ch in e.channels.items():
            st = getattr(ch, "style", None)
            chans.append({"source": src, "style": st.name if st else "", "structured": bool(st and st.structured),
                          "max_chars": st.max_chars if st else 0,
                          "threads": sum(1 for th in e.threads.values() if th.source == src),
                          "replies": e.stats["replies"].get(src, {})})
        # 两级过滤（§3.1）：门禁挡掉了什么、推断候选的研判、投机执行（§3.4）、订阅变化（§3.2）
        reasons = {}
        for d in fin:
            if d["what"] == "filtered":
                reasons[d["reason"]] = reasons.get(d["reason"], 0) + 1
        decs = [d for th in e.threads.values() for d in th.decisions if d["at"] >= since]
        inferred = [d for d in decs if d.get("strength") == "inferred"]
        gate_view = {"accept_mode": e.policy.accept_mode, "policy_version": e.policy.version,
                     "rules": [{"id": r.id, "name": r.name, "speculative": r.speculative} for r in e.policy.enabled_rules()],
                     "filtered": [{"reason": k, "text": REASON_TEXT.get(k, k), "n": v} for k, v in sorted(reasons.items(), key=lambda x: -x[1])],
                     "inferred_evals": len(inferred), "inferred_accept": sum(1 for d in inferred if d["outcome"] == "accept"),
                     "would_accept": sum(1 for d in inferred if d.get("would_accept")),
                     "speculative": {"started": sum(1 for k in created if k.mandate.speculative),
                                     "delivered": sum(1 for k in ended if k.mandate.speculative and k.ended["outcome"] == "completed"),
                                     "discarded": sum(1 for k in ended if k.ended["outcome"] == "discarded")},
                     "handback": e.stats["handback"], "follow": e.stats["follow"],
                     "max_hops": e.policy.max_hops, "hop_limit": e.stats.get("hop_limit", 0)}
        # 执行端（§5）：执行器在远程时，看在线的执行端和排队的活
        hub = getattr(e.worker_exec, "hub", None)
        remote = hub.view() if hub else None
        store = {"on": bool(e.store), "errors": e.stats.get("store_errors", 0)}
        # 系统问题（只放需要人处理的）
        problems = []
        recent = list(e.rounds)[-3:]
        if recent and all(r["error"] for r in recent):
            problems.append({"what": "总管连续几轮出错，新消息没人评估", "detail": recent[-1]["error"][:300]})
        bad = [a for k in tickets for a in k.assignments if a.error and a.state != "cancelled" and (a.ended_at or 0) >= now - 3600]
        if len(bad) >= 2:
            problems.append({"what": f"执行器最近一小时出错 {len(bad)} 次", "detail": bad[-1].error[:300]})
        if remote and remote["queued"] and not any(d["online"] for d in remote["devices"]) and remote["oldest_queued_sec"] > 60:
            problems.append({"what": f"没有在线的执行端，{remote['queued']} 件活在排队",
                             "detail": "打开你电脑上的执行端（python -m opcsuperagent.daemon），或者检查网络；活不会丢，执行端连上就开始做"})
        if e.stats.get("store_errors"):
            problems.append({"what": "写数据库出错", "detail": e.stats.get("store_error", "")})
        if longest > 120:                                      # 短暂排队是正常的，等超过 2 分钟才算问题
            problems.append({"what": f"{len(waiting)} 个工单等执行器槽位，最久等了 {int(longest // 60)} 分钟",
                             "detail": f"槽位 {e.max_workers} 个都在用；可以调大并发上限，或者看看是不是有工单卡住了"})
    return {"at": now, "hours": hours, "needs": needs, "problems": problems, "flow": flow, "router": router, "gate": gate_view, "channels": chans, "remote": remote, "store": store,
            "watchdog": e.watchdog.view(hours) if e.watchdog else None,
            "work": work, "executor": executor, "flow_text": FINAL_TEXT, "outcome_text": OUTCOME_TEXT}


def tickets(e, which="open"):
    with e.lock:
        rows = [ticket_row(e, k) for k in e.tickets.values()]
    sel = {"open": lambda r: not r["ended"], "ended": lambda r: bool(r["ended"]), "all": lambda r: True}[which]
    return sorted([r for r in rows if sel(r)], key=lambda r: -r["id"])


def ticket_detail(e, tid):
    with e.lock:
        k = e.tickets.get(int(tid))
        if not k:
            return None
        origin = e.triggers.get(k.mandate.trigger_id)
        th = e.threads.get(k.origin_thread)
        dec = next((d for d in (th.decisions if th else []) if d["ticket"] == k.id and d["outcome"] == "accept"), None)
        return {**ticket_row(e, k), "mandate": {"requester": k.mandate.requester, "strength": k.mandate.strength,
                                                "scope": k.mandate.scope, "trigger": k.mandate.trigger_id,
                                                "rules": list(k.mandate.rules), "speculative": k.mandate.speculative,
                                                "policy_version": k.mandate.policy_version},
                "origin": origin.line() if origin else "", "decision": dec, "decision_reason": k.decision_reason,
                "watchdog": e.watchdog.for_ticket(k.id) if e.watchdog else [], "hold": k.hold,
                "inputs_waiting": [x.line() if hasattr(x, "line") else str(x) for _, x in k.inputs],
                "assignments": [{"id": a.id, "state": a.state, "queued_at": a.queued_at, "started_at": a.started_at,
                                 "ended_at": a.ended_at, "error": a.error,
                                 "delivered": [{"at": e.triggers[i].at, "line": e.triggers[i].line()} for i in a.delivered if i in e.triggers]} for a in k.assignments],
                "reports": [{"kind": r.kind, "summary": r.summary, "result": r.result, "question": r.question, "at": r.at,
                             "detail": r.detail, "links": list(r.links),
                             "deliver": r.deliver, "follow": list(r.follow), "unrelated": list(r.unrelated),
                             "handback": list(r.handback), "handback_reason": r.handback_reason}
                            for r in k.reports]}


def threads(e, which="active", hours=24):
    since = time.time() - hours * 3600
    with e.lock:
        out = []
        for th in e.threads.values():
            last = th.triggers[-1].at if th.triggers else 0
            live = [i for i in th.subscribers if not e.tickets[i].ended]
            keep = {"subscribed": bool(live), "evaluating": th.evaluating or bool(th.queued),
                    "active": last >= since, "all": True}[which]
            if keep:
                out.append({"key": th.key, "source": th.source, "triggers": len(th.triggers), "last": last,
                            "first": th.triggers[0].text[:60] if th.triggers else "", "subscribers": sorted(th.subscribers),
                            "evaluating": th.evaluating, "queued": len(th.queued),
                            "last_decision": (th.decisions[-1] if th.decisions else None)})
    return sorted(out, key=lambda x: -x["last"])


def thread_detail(e, key):
    with e.lock:
        th = e.threads.get(key)
        if not th:
            return None
        fin = final_dispositions(e)
        return {"key": th.key, "source": th.source,
                "subscribers": [dict(ticket_row(e, e.tickets[i]), kind=kind) for i, kind in sorted(th.subscribers.items())],
                "triggers": [{"id": t.id, "line": t.line(), "disposition": FINAL_TEXT.get(
                    (fin[t.id]["outcome"] if fin.get(t.id, {}).get("what") == "decided" else fin.get(t.id, {}).get("what")), ""),
                    "reason": REASON_TEXT.get(fin.get(t.id, {}).get("reason"), "") if fin.get(t.id, {}).get("what") == "filtered" else ""}
                    for t in reversed(th.triggers)],
                "decisions": list(reversed(th.decisions))}


def decisions(e, hours=24, outcome=None):
    since = time.time() - hours * 3600
    with e.lock:
        out = [dict(d, thread=th.key) for th in e.threads.values() for d in th.decisions
               if d["at"] >= since and (outcome is None or d["outcome"] == outcome
                                        or (outcome == "would_accept" and d.get("would_accept"))
                                        or (outcome == "inferred" and d.get("strength") == "inferred"))]
    return sorted(out, key=lambda d: -d["at"])


def policy(e):
    """当前策略：接单模式、规则、各来源的名单和准入表（面板只读展示，改动走代码或 POST /api/policy/mode）。"""
    from .policy import ADMISSION_DEFAULTS
    with e.lock:
        P = e.policy
        return {"version": P.version, "accept_mode": P.accept_mode,
                "rules": [{"id": r.id, "name": r.name, "instruction": r.instruction, "enabled": r.enabled, "speculative": r.speculative} for r in P.rules],
                "sources": {n: {"allowed": sorted(sp.allowed), "bots": sorted(sp.bots), "receive_all": sorted(sp.receive_all),
                                "admission": sp.admission, "ignore_patterns": sp.ignore_patterns} for n, sp in P.sources.items()},
                "admission_defaults": ADMISSION_DEFAULTS}
