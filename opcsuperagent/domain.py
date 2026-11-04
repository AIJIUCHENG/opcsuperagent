"""领域模型。概念和规则参考 deepseek-ai/dsh-superagent-prototype 的 docs/001-domain.md，第一步只保留双层架构需要的部分。

流程：Source 产生 Trigger → Trigger 属于某个 Thread → 订阅这个 Thread 的 Ticket 直接收到（扇出）；
其余进入这个 Thread 的 Eval（门禁 + 总管研判）→ Decision → accept 时建 Ticket（带 Mandate）→ Assignment 交给执行器 → Report → 经 Channel 回到原话题。
"""
import itertools
import time
from dataclasses import dataclass, field

_counters = {}


def nid(kind="x"):
    """每类对象各自编号：trigger 1、2、3……，ticket 1、2、3……"""
    return next(_counters.setdefault(kind, itertools.count(1)))


def bump(kind, last):
    """恢复存储时用：保证之后的编号接在已有编号后面。"""
    c = _counters.get(kind)
    cur = next(c) if c else 1
    _counters[kind] = itertools.count(max(cur, last + 1))


@dataclass(frozen=True)
class Trigger:
    """一条不可变的事件。属于一个 Thread（由 Source 决定，比如飞书的话题：回复链的根消息）。"""
    source: str                 # 来源实例，如 console、feishu
    thread: str                 # 所属 Thread 的键
    actor: str                  # 谁发的（来源自己的身份，不跨来源映射）
    text: str
    addressed: bool = True      # 是否直接对着 Agent 说（私聊 / @）；门禁用
    is_person: bool = True      # 人还是机器人 / CI
    ref: str = ""               # 这条消息在来源里的引用（回复它时用）
    scope: str = "dm"           # 接收范围（准入表的行）：dm 私聊、chat:群名、repo:… 由来源决定
    hops: int = 0               # 跳数：外面进来的是 0；工单引出的（交回、以后的项目事件）在工单层数上 +1，执行器改不了
    id: int = field(default_factory=lambda: nid("trigger"))
    at: float = field(default_factory=time.time)

    def line(self):
        return f"#{self.id} [{time.strftime('%H:%M', time.localtime(self.at))}] {self.actor}：{self.text}"


@dataclass
class Thread:
    """按时间排列的 Trigger。同一时刻最多一个 Eval；Eval 进行中到达的 Trigger 合进下一批。持有它的订阅。"""
    key: str
    source: str
    triggers: list = field(default_factory=list)
    queued: list = field(default_factory=list)      # 等待 Eval 的 Trigger
    evaluating: bool = False
    subscribers: dict = field(default_factory=dict)  # 订阅它的工单 {工单 id: "own" 自己的话题 | "context" 只看上下文}
    decisions: list = field(default_factory=list)   # 这个话题上的决定历史 [{at, outcome, triggers, ticket, reason}]


@dataclass(frozen=True)
class Mandate:
    """accept 授予的东西：谁、以什么强度、在什么范围内。不可变；范围更大就是新工单。"""
    requester: str
    strength: str               # explicit 明确 / inferred 推断
    scope: str                  # 允许做的事（总管写的任务说明）
    trigger_id: int
    policy_version: int = 1
    rules: tuple = ()           # 推断时命中的规则 id
    speculative: bool = False   # 投机执行：后台先做，有价值才交付，否则安静丢弃（文章 §3.4）
    hops: int = 0               # 这个工单在第几层：等于引出它的消息的跳数


@dataclass
class Report:
    """执行器的汇报。progress 只记内部；ready / blocked / failed / dropped / waiting 改变工单阶段。"""
    kind: str                   # progress | waiting | ready | blocked | failed | dropped
    summary: str = ""           # 给看板的一句话
    result: str = ""            # 给人看的一句话结果（ready 时发到原话题）
    detail: str = ""            # 完整记录：做了什么、怎么验证的（只在结构化信道里出现，§4.2）
    links: tuple = ()           # 结果的链接（PR、文档、表格）
    question: str = ""          # 要人回答的一个具体问题（Attention）
    deliver: bool = True        # 投机执行时：结果有价值才交付
    follow: tuple = ()          # 要跟随（只看上下文）的相关话题（§3.2）
    unrelated: tuple = ()       # 发现无关、要退订的话题
    handback: tuple = ()        # 交回总管重新评估的消息 id（超出范围或属于别的工单）
    handback_reason: str = ""
    at: float = field(default_factory=time.time)


REPORT_KINDS = ("progress", "waiting", "ready", "blocked", "failed", "dropped")


@dataclass
class Assignment:
    """工单交给某个执行器的一次绑定：pending → running → ended。"""
    id: int
    ticket_id: int
    executor: str
    state: str = "pending"
    session: str | None = None
    queued_at: float = field(default_factory=time.time)
    started_at: float | None = None
    ended_at: float | None = None
    error: str | None = None
    delivered: list = field(default_factory=list)   # 跑的过程中直接送进去的消息 id（全双工，§4.1）


@dataclass
class Ticket:
    """一件被授权的工作。只有 Eval 能创建。open ↔ ended；人在它订阅的话题里说话会让 ended 的工单恢复（人叫停的除外）。"""
    id: int
    title: str
    mandate: Mandate
    origin_thread: str
    channel: str                # 结果回到哪个来源
    inputs: list = field(default_factory=list)       # 待交给执行器的输入（扇出的 Trigger、总管的补充说明）
    assignments: list = field(default_factory=list)
    reports: list = field(default_factory=list)
    session: str | None = None  # 执行器会话（续接）
    ended: dict | None = None   # {"at", "by", "outcome"}
    decision_reason: str = ""   # 开这个工单的决定说了什么
    stopped_by_person: bool = False
    created: float = field(default_factory=time.time)
    hold: bool = False          # 看门狗找了人、在等人回话：不自动派工（§6）

    @property
    def tag(self):
        return f"#{self.id}"

    @property
    def latest(self):
        return self.reports[-1] if self.reports else None

    def stage(self, running: bool):
        """参考原型 docs/003-execution.md 的阶段表（第一步的子集），从上往下第一条命中的为准。"""
        r = self.latest
        if self.ended:
            return "ended"
        if r and r.question:
            return "person/answer"
        if r and r.kind in ("blocked", "failed") and not self.inputs:
            return f"person/{r.kind}"
        if running:
            return "working"
        if self.inputs or not self.assignments:
            return "working/queued"
        return "idle"

    def board_line(self, running=False):
        r = self.latest
        return f"- 工单 {self.tag}「{self.title}」[{self.stage(running)}]：{(r.summary if r else '刚开始')}"
