"""模拟流量：用 Mock 执行器持续产生真实感的使用场景，让面板有东西可看。不调用任何模型。
python -m opcsuperagent.panel --demo 会用到它；设计站上的在线面板也是它在驱动。"""
import json
import random
import threading
import time

from .channels.console import ConsoleChannel
from .channels.style import GITHUB
from .engine import Engine
from .daemon import Agent
from .executors.mock import MockExecutor
from .remote import Hub, RemoteExecutor, agent_api
from .watchdog import Watchdog
from .policy import Policy, Rule, SourcePolicy

REQUESTS = ["回溯一遍全年订单（很慢）", "看下今天的抖音爆款数据", "查下3号店为什么没单", "整理一下本周选题", "对比两家店的投流消耗", "写一份 PPT 报价模板",
            "汇总昨天的客服问题", "把上周的复盘做成表格", "检查小程序的报错日志", "抓一下抖音热榜，可能要登录", "统计各家店的退款率"]
ISSUES = ["支付页偶尔报错，修一下，提个 PR", "订单导出少了退款列，补上并提 PR", "小程序首页白屏，查一下原因"]
GROUP = ["小程序支付页报错了，帮忙修一下", "这个按钮颜色要不要改？大家讨论下", "中午吃什么", "后台崩了，修一下吧", "竞品那个功能挺好的"]
CI = ["构建失败：test_order 超时", "测试失败：支付回调断言不通过，无法复现", "构建失败：依赖版本冲突"]
FOLLOWUPS = ["先看昨天的", "加一个对比图", "只看前 10 名", "顺便导出成表格", "口径按自然日算"]


def demo_policy(owner):
    """演示策略：群聊接收全部消息，CI 机器人可以产生推断候选；两条规则，CI 那条投机执行；接单模式 auto。"""
    return Policy(accept_mode="auto", default_allowed={owner}, rules=[
        Rule("ci-fix", "CI 失败先试修", "CI 机器人报【构建失败/测试失败】时，后台先复现并尝试修复；修不了就安静放弃", speculative=True),
        Rule("bug-fix", "群里报 bug 要修", "群里有人报【报错/崩了】并明确要修时开工单；讨论、偏好、别家的产品都不算")],
        sources={"console": SourcePolicy(allowed={owner}, bots={"ci-bot"}, receive_all={"chat:demo"},
                                            admission={"chat:demo": {"unlisted_unaddressed": "inferred"}}, ignore_patterns=[r"收到|\+1|👍"])})


class Simulation:
    def __init__(self, speed=1.0, owner="JIUCHENG", max_tickets=60):
        self.speed, self.owner, self.max_tickets = speed, owner, max_tickets
        self.lock = threading.Lock()
        self._new_engine()
        self.stopped = False

    def _new_engine(self):
        self.ch = ConsoleChannel(quiet=True, me=self.owner)
        self.gh = ConsoleChannel(quiet=True, me=self.owner, source="github", style=GITHUB)
        if not getattr(self, "hub", None):                    # 存算分离（§5）：活交给两台“电脑”上的执行端去做
            self.hub = Hub("sim", lease=30)
            self.agents = {}
            for name, slots in (("JIUCHENG 的电脑", 2), ("办公室电脑", 1)):
                self._agent_up(name, slots)
        self.engine = Engine([self.ch, self.gh], MockExecutor(think_seconds=(1.0, 2.5)), RemoteExecutor(self.hub),
                             max_workers=3, policy=demo_policy(self.owner), executor_name="remote")
        if getattr(self, "wd", None):
            self.wd.stopped.set()
        # 看门狗（§6）：演示用的时长调短了，几分钟内就能看到它提醒、重派、找人
        self.wd = Watchdog(self.engine, {"run_warn_s": 60, "run_max_s": 150, "max_retries": 1, "remind_after_s": 600}).start()
        self.started = time.time()

    def _agent_up(self, name, slots):
        api = lambda path, payload: agent_api(self.hub, path, "POST", json.dumps(payload).encode(), "Bearer sim")[1]
        ex = MockExecutor(work_seconds=(4, 18), chance={"blocked": .06, "failed": .04})
        self.agents[name] = (Agent("sim", "sim", ex, device=name, slots=slots, roles=("worker",), poll=2, opener=api).start(), slots)

    def _devices(self):
        """办公室电脑偶尔“合上盖子”几分钟：它手上的活会被收回，交给另一台。"""
        ag, slots = self.agents["办公室电脑"]
        if not ag.stopped.is_set() and random.random() < .03:
            ag.stopped.set()
            ag.poll_every = 10 ** 6                           # 正在做的那件也不再汇报（模拟掉线）
            self.down_until = time.time() + random.uniform(120, 300) / self.speed
        elif ag.stopped.is_set() and time.time() > getattr(self, "down_until", 0):
            self._agent_up("办公室电脑", slots)

    def step(self):
        self._devices()
        e, ch = self.engine, self.ch
        open_tickets = [k for k in e.tickets.values() if not k.ended]
        waiting = [k for k in open_tickets if k.latest and (k.latest.question or k.latest.kind in ("blocked", "failed"))]
        r = random.random()
        for k in waiting:                                       # 没人在面板上处理的，过一会儿“本人”自己回复
            if time.time() - k.latest.at > 90 / self.speed and random.random() < .5:
                e.receive(self._ch(k).say("登好了" if k.latest.question else "权限开好了，再试一次", reply_to=self._ref(k)))
                return
        if r < .06:
            e.receive(self.gh.say(random.choice(ISSUES)))
            return
        if r < .45 or not e.tickets:
            e.receive(ch.say(random.choice(REQUESTS)))
        elif r < .65 and open_tickets:
            k = random.choice(open_tickets)
            e.receive(self._ch(k).say(random.choice(FOLLOWUPS), reply_to=self._ref(k)))
        elif r < .75:
            e.receive(ch.say(random.choice(["3号店那个怎么样了", "现在都在做什么", "进度怎么样"])))
        elif r < .83:
            e.receive(ch.say(random.choice(["谢谢", "好的"])))
        elif r < .88:
            x = random.random()
            if x < .55:
                e.receive(ch.say(random.choice(GROUP), addressed=False, actor=random.choice([self.owner, "小王"])))
            elif x < .8:
                e.receive(ch.say(random.choice(CI), addressed=False, actor="ci-bot", is_person=False))
            else:
                e.receive(ch.say(random.choice(["帮我也查一下", "收到"]), actor="路人"))
        elif r < .93:
            e.receive(ch.say("收到", addressed=False))
        elif open_tickets:
            e.receive(ch.say(f"#{random.choice(open_tickets).id} 算了，不用做了"))

    def _ch(self, k):
        return self.gh if k.channel == "github" else self.ch

    def _ref(self, k):
        ch = self._ch(k)
        return next((ref for ref, th in ch.msg_thread.items() if th == k.origin_thread), "")

    def run(self):
        while not self.stopped:
            try:
                with self.lock:
                    if len(self.engine.tickets) >= self.max_tickets and self.engine.idle.is_set():
                        self._new_engine()                     # 演示环境定期清空，内存不会一直涨
                    self.step()
            except Exception as ex:                             # 演示流量出错不影响面板
                print("simulate:", ex, flush=True)
            time.sleep(random.uniform(5, 14) / self.speed)

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()
        return self
