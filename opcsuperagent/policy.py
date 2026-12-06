"""策略（Policy）与门禁：两级过滤的第一级（程序层 Fast Path，文章 §3.1）。
概念参考 DeepSeek 研究原型 docs/002-authorization.md：准入表、机器人名单、规则、接单模式。

门禁只做确定性判断，给出强度：
  explicit 明确请求 · inferred 推断候选 · None 不放行（带原因）
推断候选还要经过第二级（语义层 Slow Path）：总管对照每一条已启用的规则研判。
"""
import re
from dataclasses import dataclass, field

CELL_CHOICES = {
    "listed_unaddressed": ("inferred", "ignore"),              # 在允许名单里、没直接对着 Agent 说
    "unlisted_addressed": ("explicit", "inferred", "ignore"),  # 不在名单里、对着 Agent 说
    "unlisted_unaddressed": ("inferred", "ignore"),            # 不在名单里、没对着 Agent 说
}
ADMISSION_DEFAULTS = {"listed_unaddressed": "inferred", "unlisted_addressed": "ignore", "unlisted_unaddressed": "ignore"}
ACCEPT_MODES = ("off", "observe", "auto")   # off 只处理明确请求 · observe 推断候选只记录“本会开工单” · auto 真的开


@dataclass
class Rule:
    """团队写下的、允许主动开工的规则。instruction 是给总管看的自然语言（语义层的扩展点）。"""
    id: str
    name: str
    instruction: str
    enabled: bool = True
    speculative: bool = False      # 命中后投机执行：后台先做，有价值才交付（§3.4）


@dataclass
class SourcePolicy:
    allowed: set = field(default_factory=set)            # 允许发起工作的人（来源自己的身份）
    bots: set = field(default_factory=set)               # 可以产生推断候选的机器人
    receive_all: set = field(default_factory=set)        # 接收全部消息的范围（否则只收对着 Agent 的）
    admission: dict = field(default_factory=dict)        # {范围: {格子: 选择}}，没写的用默认
    ignore_patterns: list = field(default_factory=list)  # 程序层直接丢掉的消息（正则），如“收到”“+1”
    standing: dict = field(default_factory=dict)         # 常设请求 {事件来源: owner 写的话}：这类事件来了要做什么（配置里的 events）

    def cell(self, scope, name):
        v = (self.admission.get(scope) or {}).get(name) or ADMISSION_DEFAULTS[name]
        if v not in CELL_CHOICES[name]:
            raise ValueError(f"准入表 {scope}.{name} 不能是 {v}")
        return v


@dataclass
class Policy:
    version: int = 1
    accept_mode: str = "observe"
    rules: list = field(default_factory=list)
    sources: dict = field(default_factory=dict)          # {来源: SourcePolicy}
    default_allowed: set = field(default_factory=set)    # 没单独配置的来源用这份允许名单
    max_hops: int = 8                                    # 跳数熔断：工单引出的流转最多传几层（见 trusted / Engine._hop_guard）

    def source(self, name) -> SourcePolicy:
        if name not in self.sources:
            self.sources[name] = SourcePolicy(allowed=set(self.default_allowed))
        return self.sources[name]

    def enabled_rules(self):
        return [r for r in self.rules if r.enabled]

    def changed(self, **kw):
        """改策略就升版本号：工单的授权记着它依据的版本。"""
        for k, v in kw.items():
            setattr(self, k, v)
        self.version += 1
        return self.version


def trusted(policy: Policy, t):
    """指令和数据分离：只有允许名单里的人说的话算“指令”；机器人、名单外的人、系统转来的内容都只是“资料”。"""
    sp = policy.source(t.source)
    return bool(t.is_person and (not sp.allowed or t.actor in sp.allowed))   # 和门禁同一个口径：没设名单 = 人人都在名单里


def gate(policy: Policy, t):
    """返回 (强度, 原因)。强度 None 表示不放行。原因用代码，面板翻译成人话。"""
    sp = policy.source(t.source)
    for pat in sp.ignore_patterns:
        if re.fullmatch(pat, t.text.strip()):
            return None, "ignore_pattern"
    receive_all = t.scope in sp.receive_all or t.scope == "dm"
    if not t.is_person:
        if t.actor in sp.standing:                       # 登记过的事件来源：owner 预先说好了这类事要做什么，算明确请求
            return "explicit", "standing"              # 事件内容本身仍是资料（trusted 为假），常设请求另外给总管和执行器
        if t.actor in sp.bots and (t.addressed or receive_all):
            strength = "inferred"
        else:
            return None, "bot_not_listed"
    else:
        listed = not sp.allowed or t.actor in sp.allowed
        if listed and t.addressed:
            return "explicit", "listed_addressed"
        if not t.addressed and not receive_all:
            return None, "not_received"
        cell = "listed_unaddressed" if listed else ("unlisted_addressed" if t.addressed else "unlisted_unaddressed")
        strength = sp.cell(t.scope, cell)
        if strength == "ignore":
            return None, cell
    if strength == "inferred" and policy.accept_mode == "off":
        return None, "mode_off"
    return strength, "admitted"


REASON_TEXT = {
    "ignore_pattern": "程序层规则直接丢掉", "bot_not_listed": "不在机器人名单里的机器人", "not_received": "这个范围只收对着 Agent 的消息",
    "listed_unaddressed": "名单里的人没对着 Agent 说（准入表：忽略）", "unlisted_addressed": "不在名单里的人（准入表：忽略）",
    "unlisted_unaddressed": "不在名单里、没对着 Agent 说", "mode_off": "接单模式是 off，只处理明确请求",
    "hop_limit": "跳数熔断：这条链已经转了太多层，停下来等人",
}
