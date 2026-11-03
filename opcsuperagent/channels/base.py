"""信道（Channel）：话题的写入端。系统只通过 reply 对人说话，并说明用途：
acknowledgement 确认收到并说清要做什么 / answer 回答 / result 结果 / attention 请人回答一个具体问题。
来源（Source）负责把收到的消息翻译成 Trigger，并决定它属于哪个话题（Thread）。"""

PURPOSES = ("acknowledgement", "answer", "result", "attention")


class Channel:
    source = "channel"          # 对应的来源名（Trigger.source），引擎按它把回复送回原信道
    style = None                # 信道风格（channels/style.py），决定同一件事怎么说

    def reply(self, thread: str, purpose: str, text: str, reply_to: str = "") -> str:
        """在话题里发一条消息（回复 reply_to 那条），返回消息引用。"""
        raise NotImplementedError
