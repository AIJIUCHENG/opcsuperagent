"""多信道（文章 §4.2）：同一件事，在不同信道上说法不同。
IM（飞书、微信、终端）是“送达通知”：一句话的结果 + 链接 + 必要的下一步，不是工作报告；
GitHub / 邮件是“记录”：标题、详情、链接，结构化，可以长；
执行器的汇报里同时有给人看的一句话（result）和完整记录（detail），由信道决定用哪部分、怎么排。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Style:
    name: str
    max_chars: int = 0          # 一条消息最多多少字（0 不限）
    markdown: bool = True
    structured: bool = False    # 带详情（标题 + 正文 + 链接 + 需要你做的）

    def describe(self):
        if self.structured:
            return f"{self.name}：结构化记录，标题一句话，详情分段，链接单列"
        return f"{self.name}：即时消息，一两句话，{self.max_chars} 字以内，只说结果、链接和需要你做的"


IM = Style("im", 120, markdown=True)
CONSOLE = Style("console", 160, markdown=False)
GITHUB = Style("github", 0, markdown=True, structured=True)
EMAIL = Style("email", 0, markdown=False, structured=True)

ATTENTION_TAIL = {"im": "（直接回复这条消息就行）", "console": "（回复这条消息就行）",
                  "github": "回复这条评论即可继续。", "email": "直接回复这封邮件即可继续。"}


def _cut(text, n):
    return text if not n or len(text) <= n else text[: n - 1] + "…"


def render(style: Style, purpose: str, headline: str, detail: str = "", links=(), action: str = "") -> str:
    """把一条要说的话按信道风格排好。headline 是一句话的结论；detail 只在结构化信道里出现。"""
    headline = (headline or "").strip()
    links = [l for l in (links or ()) if l]
    if not style.structured:
        parts = [headline]
        if links:
            parts.append(" ".join(f"[链接]({l})" if style.markdown else l for l in links[:2]))
        if action:
            parts.append(action)
        if purpose == "attention":
            parts.append(ATTENTION_TAIL.get(style.name, ""))
        body = " ".join(p for p in parts if p)
        if len(body) > (style.max_chars or 10 ** 9):            # 超长：先保住结论和链接，删掉说明
            keep = " ".join(p for p in parts[1:] if p)
            body = _cut(headline, style.max_chars - len(keep) - 1) + " " + keep if len(keep) < style.max_chars // 2 else _cut(body, style.max_chars)
        return body.strip()
    out = [f"**{headline}**" if style.markdown and purpose in ("result", "attention") else headline]
    if detail and purpose in ("result", "attention"):
        out += ["", detail.strip()]
    if links:
        out += ["", *(f"- {l}" for l in links)]
    if action:
        out += ["", ("**需要你：**" if style.markdown else "需要你：") + action]
    if purpose == "attention":
        out += ["", ATTENTION_TAIL.get(style.name, "")]
    return "\n".join(out).strip()
