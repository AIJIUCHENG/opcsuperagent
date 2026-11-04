"""远程执行（文章 §5 存算分离的“算”）：引擎（Loop + 状态）在云端，真正干活的执行器跑在你自己的电脑上（BYOM，自带模型）。

  云端：RemoteExecutor 把一次执行变成一个 Job 放进队列；HTTP 接口 agent_api 给执行端用。
  端侧：daemon.py 常驻，主动连云端（不需要公网 IP、不开端口）：认领 Job → 用本机的执行器跑 → 跑的过程中
        定期问云端有没有补充 / 叫停 → 交回结果。凭据、代码、模型额度都留在本机，云端只看得到提示词和结果。

可靠性：
  · 心跳：执行端每次请求都算心跳；超过 LEASE 秒没动静，它手上的 Job 收回、重新排队（换一台、或等它回来），
    重新派时带上恢复说明和之前送进去的补充；
  · 一个 Job 只会被一台执行端持有；交回结果时核对持有者，过期的结果丢弃；
  · 全双工照常：Run.deliver 把补充放进 Job 的收件箱，执行端轮询时取走；Run.cancel 置位，执行端轮询时中断本机进程。"""
import hmac
import itertools
import json
import threading
import time

from .executors.base import Executor, Result, Run

LEASE = 30            # 秒：执行端多久没动静算掉线
CLAIM_WAIT = 20       # 秒：认领 Job 的长轮询最长等多久


class Job:
    def __init__(self, jid, prompt, session, role):
        self.id, self.prompt, self.session, self.role = jid, prompt, session, role
        self.state = "queued"           # queued → claimed → done
        self.device = None
        self.inbox, self.delivered = [], []
        self.attempts, self.created, self.claimed_at = 0, time.time(), None
        self.run: "RemoteRun" = None


class RemoteRun(Run):
    def __init__(self, hub, job):
        super().__init__()
        self.hub, self.job = hub, job

    def deliver(self, text):
        with self.hub.lock:
            if self.done.is_set() or self.cancelled:
                return False
            self.job.inbox.append(text)
            self.delivered.append(text)
            self.hub.cv.notify_all()
            return True

    def cancel(self):
        with self.hub.lock:
            super().cancel()                       # 引擎这边立刻作废；执行端下次轮询看到 gone 就杀掉本机进程
            self.job.state = "done"
            self.hub.jobs.pop(self.job.id, None)
            self.hub.cv.notify_all()


class Hub:
    """云端的 Job 队列 + 执行端登记表。"""

    def __init__(self, token="", lease=LEASE):
        self.token, self.lease = token, lease
        self.jobs: dict[int, Job] = {}
        self.devices = {}               # 名字 -> {last_seen, info, jobs}
        self.lock = threading.RLock()
        self.cv = threading.Condition(self.lock)
        self._ids = itertools.count(1)
        self.stats = {"jobs": 0, "requeued": 0, "stale_results": 0}
        threading.Thread(target=self._reaper, daemon=True).start()

    # ---- 引擎这一侧
    def submit(self, prompt, session, role):
        with self.lock:
            j = Job(next(self._ids), prompt, session, role)
            j.run = RemoteRun(self, j)
            self.jobs[j.id] = j
            self.stats["jobs"] += 1
            self.cv.notify_all()
            return j.run

    def _finish(self, j, res):
        j.state = "done"
        j.run.finish(res)
        self.jobs.pop(j.id, None)

    def _reaper(self):
        """收回掉线执行端手上的 Job。"""
        while True:
            time.sleep(1)
            with self.lock:
                now = time.time()
                for j in list(self.jobs.values()):
                    dev = self.devices.get(j.device or "")
                    if j.state == "claimed" and (not dev or now - dev["last_seen"] > self.lease):
                        j.state, j.device = "queued", None
                        j.attempts += 1
                        j.prompt += ("\n\n（系统说明：上一台执行端掉线了，这次换个地方接着做。先看看做到哪一步了，不要从头重复。）"
                                     + "".join(f"\n- 人：{x}" for x in j.delivered))
                        j.inbox = []
                        self.stats["requeued"] += 1
                        self.cv.notify_all()

    # ---- 执行端这一侧（HTTP）
    def _seen(self, device, info=None):
        d = self.devices.setdefault(device, {"first_seen": time.time(), "info": {}, "done": 0})
        d["last_seen"] = time.time()
        if info:
            d["info"] = info

    def claim(self, device, roles=("worker",), wait=CLAIM_WAIT):
        end = time.time() + wait
        with self.lock:
            while True:
                self._seen(device)
                if (self.devices[device]["info"].get("paused")):
                    return None
                q = sorted((j for j in self.jobs.values() if j.state == "queued" and j.role in roles),
                           key=lambda j: (j.role != "router", j.id))          # 总管的活先做：它决定后面所有人的活
                if q:
                    j = q[0]
                    j.state, j.device, j.claimed_at = "claimed", device, time.time()
                    j.inbox = []
                    return {"job": j.id, "prompt": j.prompt, "session": j.session, "role": j.role, "attempt": j.attempts}
                left = end - time.time()
                if left <= 0:
                    return None
                self.cv.wait(min(left, 5))
                self._seen(device)

    def poll(self, device, jid):
        """执行端跑的过程中定期来问：有没有补充、要不要停。也是心跳。"""
        with self.lock:
            self._seen(device)
            j = self.jobs.get(jid)
            if not j or j.device != device:
                return {"gone": True, "cancel": True}
            inbox, j.inbox = j.inbox, []
            return {"inbox": inbox, "cancel": j.run.cancelled}

    def done(self, device, jid, res):
        with self.lock:
            self._seen(device)
            j = self.jobs.get(jid)
            if not j or j.device != device:          # 已经被收回、换给别人了：这份结果作废
                self.stats["stale_results"] += 1
                return {"ok": False, "stale": True}
            self.devices[device]["done"] += 1
            self._finish(j, Result(res.get("text", ""), res.get("session"), res.get("error"), bool(res.get("limited"))))
            return {"ok": True}

    def view(self):
        now = time.time()
        with self.lock:
            return {"devices": [{"name": n, "online": now - d["last_seen"] <= self.lease, "last_seen": d["last_seen"],
                                 "info": d["info"], "done": d["done"],
                                 "running": [j.id for j in self.jobs.values() if j.device == n and j.state == "claimed"]}
                                for n, d in sorted(self.devices.items())],
                    "queued": sum(1 for j in self.jobs.values() if j.state == "queued"),
                    "oldest_queued_sec": round(max((now - j.created for j in self.jobs.values() if j.state == "queued"), default=0), 1),
                    "running": sum(1 for j in self.jobs.values() if j.state == "claimed"), **self.stats}


class RemoteExecutor(Executor):
    """引擎眼里的一个普通执行器：start() 交给 Hub 排队，由执行端认领执行。总管也可以用它（role=router），模型全在你的电脑上。"""
    supports_deliver = True

    def __init__(self, hub):
        self.hub = hub

    def start(self, prompt, session=None, role="worker"):
        return self.hub.submit(prompt, session, role)

    def run(self, prompt, session=None, role="worker"):
        return self.start(prompt, session, role).wait()


def agent_api(hub, path, method, body, auth=""):
    """执行端用的 HTTP 接口（挂在云端服务上）。path 去掉前缀后形如 /hello、/claim、/poll、/done。返回 (状态码, dict)。"""
    if not hub.token or not hmac.compare_digest(auth or "", "Bearer " + hub.token):
        return 401, {"error": "执行端口令不对"}
    if method != "POST":
        return 405, {"error": "只收 POST"}
    try:
        b = json.loads(body or b"{}")
    except ValueError:
        return 400, {"error": "body 不是 JSON"}
    dev = str(b.get("device") or "")[:60]
    if not dev:
        return 400, {"error": "缺 device"}
    if path == "/hello":
        with hub.lock:
            hub._seen(dev, {k: b.get(k) for k in ("executor", "slots", "roles", "version", "paused")})
        return 200, {"ok": True, "lease": hub.lease}
    if path == "/claim":
        with hub.lock:                              # 云端重启过、不认识这台执行端了：先让它重新报一次自己的信息，再派活
            d = hub.devices.get(dev) or {}
            if not d.get("info") and not d.get("asked"):  # 只问一次：老版本执行端不认这个信号，照常派活
                hub._seen(dev)
                hub.devices[dev]["asked"] = True
                return 200, {"job": None, "hello": True}
        job = hub.claim(dev, tuple(b.get("roles") or ("worker",)), min(float(b.get("wait", CLAIM_WAIT)), CLAIM_WAIT))
        return 200, {"job": job}
    if path == "/poll":
        return 200, hub.poll(dev, int(b.get("job", 0)))
    if path == "/done":
        return 200, hub.done(dev, int(b.get("job", 0)), b.get("result") or {})
    return 404, {"error": "not found"}
