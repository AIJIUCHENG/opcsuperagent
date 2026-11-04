"""存储（文章 §5 存算分离的“存”）：引擎的状态放进数据库，进程重启、换机器都能接着来。
只用 Python 自带的 SQLite；一张对象表（每个对象一行 JSON）+ 一张日志表（消息去向、总管每一轮）+ 键值表（统计、策略）。
接口很窄（put / append / set / load），换成 Postgres、云数据库只要重写这个文件。

写入方式：引擎改动对象时标“脏”，后台每 0.2 秒批量写一次，关闭时再写一次（flush）。
进程被硬杀最多丢最后 0.2 秒的改动；恢复时把“跑到一半”的派工当成被打断，带一句恢复说明重新派。"""
import json
import sqlite3
import threading
import time
from dataclasses import asdict

from . import domain
from .domain import Assignment, Mandate, Report, Thread, Ticket, Trigger
from .policy import Policy, Rule, SourcePolicy

RECOVERY_NOTE = "（系统说明：上一次执行被重启打断了。先看看已经做到哪一步，再接着做，不要从头重复。）"


class Store:
    def __init__(self, path):
        self.path = path
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.lock = threading.Lock()
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("CREATE TABLE IF NOT EXISTS obj (kind TEXT, key TEXT, doc TEXT, at REAL, PRIMARY KEY (kind, key))")
            self.db.execute("CREATE TABLE IF NOT EXISTS log (seq INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, doc TEXT)")
            self.db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, doc TEXT)")

    def write(self, objs=(), logs=(), kv=()):
        """一次事务写完：objs [(kind, key, doc)]，logs [(name, doc)]，kv [(key, doc)]。"""
        now = time.time()
        with self.lock:
            self.db.execute("BEGIN")
            try:
                self.db.executemany("INSERT OR REPLACE INTO obj VALUES (?,?,?,?)",
                                    [(k, str(key), json.dumps(d, ensure_ascii=False), now) for k, key, d in objs])
                self.db.executemany("INSERT INTO log (name, doc) VALUES (?,?)", [(n, json.dumps(d, ensure_ascii=False)) for n, d in logs])
                self.db.executemany("INSERT OR REPLACE INTO kv VALUES (?,?)", [(k, json.dumps(d, ensure_ascii=False)) for k, d in kv])
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise

    def load(self, kind):
        with self.lock:
            return [json.loads(d) for (d,) in self.db.execute("SELECT doc FROM obj WHERE kind=?", (kind,))]

    def logs(self, name, limit=5000):
        with self.lock:
            rows = self.db.execute("SELECT doc FROM log WHERE name=? ORDER BY seq DESC LIMIT ?", (name, limit)).fetchall()
        return [json.loads(d) for (d,) in reversed(rows)]

    def get(self, key, default=None):
        with self.lock:
            row = self.db.execute("SELECT doc FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def close(self):
        with self.lock:
            self.db.close()


# ---------------------------------------------------------------- 对象 <-> JSON
def trigger_doc(t):
    return asdict(t)


def thread_doc(th):
    return {"key": th.key, "source": th.source, "triggers": [t.id for t in th.triggers], "queued": [t.id for t in th.queued],
            "subscribers": {str(k): v for k, v in th.subscribers.items()}, "decisions": th.decisions}


def ticket_doc(k):
    return {"id": k.id, "title": k.title, "mandate": asdict(k.mandate), "origin_thread": k.origin_thread, "channel": k.channel,
            "inputs": [[kind, x.id if isinstance(x, Trigger) else x] for kind, x in k.inputs],
            "assignments": [asdict(a) for a in k.assignments], "reports": [asdict(r) for r in k.reports],
            "session": k.session, "ended": k.ended, "decision_reason": k.decision_reason,
            "stopped_by_person": k.stopped_by_person, "created": k.created, "hold": k.hold}


def policy_doc(p):
    return {"version": p.version, "accept_mode": p.accept_mode, "default_allowed": sorted(p.default_allowed), "max_hops": p.max_hops,
            "rules": [asdict(r) for r in p.rules],
            "sources": {n: {"allowed": sorted(s.allowed), "bots": sorted(s.bots), "receive_all": sorted(s.receive_all),
                            "admission": s.admission, "ignore_patterns": s.ignore_patterns} for n, s in p.sources.items()}}


def policy_from(d):
    return Policy(d["version"], d["accept_mode"], [Rule(**r) for r in d["rules"]],
                  {n: SourcePolicy(set(s["allowed"]), set(s["bots"]), set(s["receive_all"]), s["admission"], s["ignore_patterns"])
                   for n, s in d["sources"].items()}, set(d["default_allowed"]), int(d.get("max_hops", 8)))


def _tuples(d, *keys):
    return {**d, **{k: tuple(d.get(k) or ()) for k in keys}}


def restore(e, store):
    """把数据库里的状态装回引擎。返回 (要重新评估的话题, 要重新派工的工单)。"""
    triggers = {d["id"]: Trigger(**d) for d in store.load("trigger")}
    e.triggers.update(triggers)
    for d in store.load("thread"):
        th = Thread(d["key"], d["source"], [triggers[i] for i in d["triggers"] if i in triggers],
                    [triggers[i] for i in d["queued"] if i in triggers], False,
                    {int(k): v for k, v in d["subscribers"].items()}, d["decisions"])
        e.threads[th.key] = th
    resume = []
    for d in store.load("ticket"):
        k = Ticket(d["id"], d["title"], Mandate(**_tuples(d["mandate"], "rules")), d["origin_thread"], d["channel"],
                   [(kind, triggers.get(x, x) if kind in ("trigger", "context") else x) for kind, x in d["inputs"]],
                   [Assignment(**a) for a in d["assignments"]],
                   [Report(**_tuples(r, "links", "follow", "unrelated", "handback")) for r in d["reports"]],
                   d["session"], d["ended"], d["decision_reason"], d["stopped_by_person"], d["created"], d.get("hold", False))
        for a in k.assignments:
            if a.state in ("running", "pending"):         # 跑到一半被重启打断：标记，带恢复说明重新派
                a.state, a.error, a.ended_at = "interrupted", "重启打断", a.ended_at or time.time()
                if not k.ended:
                    k.inputs.append(("note", RECOVERY_NOTE))
        e.tickets[k.id] = k
        if not k.ended and k.inputs and not k.hold:
            resume.append(k)
    pol = store.get("policy")
    if pol:
        e.policy = policy_from(pol)
    st = store.get("stats")
    if st:
        e.stats.update(st)
    for kind, n in (store.get("counters") or {}).items():
        e._ctr[kind] = __import__("itertools").count(n + 1)
    domain.bump("trigger", max(triggers, default=0))
    e.strength.update({int(k): v for k, v in (store.get("strength") or {}).items()})
    e.handed_back.update({int(k): [tuple(x) for x in v] for k, v in (store.get("handed_back") or {}).items()})
    e.trigger_hops.update({int(k): int(v) for k, v in (store.get("trigger_hops") or {}).items()})
    e.dispositions.extend(store.logs("disposition", e.dispositions.maxlen))
    last = {}
    for d in e.dispositions:
        last[d["trigger"]] = d["what"]
    for tid, what in last.items():                        # 重启时正在评估的消息（取出了队列、还没有决定）：放回队列
        t = triggers.get(tid)
        th = e.threads.get(t.thread) if t else None
        if what == "queued" and th and t not in th.queued:
            th.queued.append(t)
    e.rounds.extend(store.logs("round", e.rounds.maxlen))
    for th in e.threads.values():
        th.queued.sort(key=lambda t: t.id)
    return [th for th in e.threads.values() if th.queued], sorted(resume, key=lambda k: k.id)
