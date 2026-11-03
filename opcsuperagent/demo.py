"""演示：用 Mock 执行器把双层架构和第 3 章的主要场景跑一遍。python -m opcsuperagent.demo"""
import time

from .channels.console import ConsoleChannel
from .engine import Engine
from .executors.mock import MockExecutor
from .channels.style import GITHUB
from .simulate import demo_policy
from .watchdog import Watchdog


def wait(e, sec=10):
    end = time.time() + sec
    time.sleep(0.05)
    while time.time() < end and not e.idle.is_set():
        time.sleep(0.05)


def _until(cond, sec=5):
    end = time.time() + sec
    while time.time() < end and not cond():
        time.sleep(0.02)


def main(quiet=False):
    ch = ConsoleChannel(quiet)
    gh = ConsoleChannel(quiet, source="github", style=GITHUB)       # 第二个来源：GitHub（结构化信道）
    e = Engine([ch, gh], MockExecutor(think_seconds=0.3), MockExecutor(work_seconds=1.0), policy=demo_policy("JIUCHENG"))
    say = (lambda *a: None) if quiet else print
    wd = Watchdog(e, {"interval_s": 0.2, "run_warn_s": 2, "run_max_s": 3.5, "max_retries": 1}).start()   # 演示用的时长很短

    say("\n== 1 两件事分开说 → 总管各开一个工单，并行去做，结果回到各自的话题")
    a = ch.say("看下今天的数据")
    b = ch.say("查下3号店为什么没单")
    e.receive(a); e.receive(b)
    time.sleep(0.5)

    say("\n== 2 在 3 号店那个话题里补充 → 工单订阅了这个话题，直接收到（扇出），不经过总管")
    e.receive(ch.say("先看昨天的", reply_to=b.ref))
    wait(e)

    say("\n== 3 问进度 → 总管看看板直接回答，不开工单")
    e.receive(ch.say("3号店那个怎么样了"))
    wait(e)

    say("\n== 4 总管正忙时连来三条 → 下一轮合成一批")
    for t in ("整理一下本周选题", "谢谢", "顺便把 #1 的图表也补上"):
        e.receive(ch.say(t))
    wait(e)

    say("\n== 5 需要人本人做的事 → 工单停下，在原话题请你处理；你回复后它接着做")
    c = ch.say("抓一下抖音热榜，可能要登录")
    e.receive(c)
    wait(e)
    e.receive(ch.say("登好了", reply_to=c.ref))
    wait(e)

    say("\n== 6 §3.1 门禁（程序层）：不在名单里的人、“收到”，直接挡掉，不进总管")
    e.receive(ch.say("帮我也查一下", actor="路人"))
    e.receive(ch.say("收到", addressed=False))
    wait(e)

    say("\n== 7 §3.1 推断候选（语义层）：群聊没点名 Agent → 对照规则逐条研判；闲聊和讨论安静忽略，报 bug 要修才开工单")
    e.receive(ch.say("中午吃什么", addressed=False))
    e.receive(ch.say("这个按钮颜色要不要改？大家讨论下", addressed=False))
    bug = ch.say("后台崩了，修一下吧", addressed=False)
    e.receive(bug)
    wait(e)

    say("\n== 8 §3.2 交回总管：在工单的话题里说了另一件事 → 执行器交回，总管另开工单")
    e.receive(ch.say("另一件事：查下退款率", reply_to=bug.ref))
    wait(e)

    say("\n== 9 §3.4 投机执行：CI 报构建失败 → 后台先修，修好了才说；复现不了就安静丢弃（下面只会看到一条结果）")
    e.receive(ch.say("构建失败：test_order 超时", addressed=False, actor="ci-bot", is_person=False))
    e.receive(ch.say("测试失败：回调断言不通过，无法复现", addressed=False, actor="ci-bot", is_person=False))
    wait(e)

    say("\n== 10 §4.1 全双工：工单正在跑，你补充一句 → 直接送进正在跑的执行，不等下一轮、不重来")
    w = ch.say("做一份本周复盘")
    e.receive(w)
    _until(lambda: bool(e.runs))
    e.receive(ch.say("加一个和上周的对比", reply_to=w.ref))
    wait(e)

    say("\n== 11 §4.1 叫停是真的停：执行跑到一半，说“算了” → 执行立刻中断，不会再冒出结果")
    x = ch.say("统计各家店的退款率")
    e.receive(x)
    _until(lambda: e.runs)
    tid = max(e.tickets)
    e.receive(ch.say(f"#{tid} 算了，不用做了"))
    wait(e)

    say("\n== 12 §4.2 多信道：同一套流程，GitHub 上的请求回到 GitHub，给结构化记录（IM 上只说一句话）")
    e.receive(gh.say("支付页偶尔报错，修一下，提个 PR"))
    e.receive(ch.say("把今天的数据整理一下，提个 PR"))
    wait(e)

    say("\n== 13 §6 看门狗：一件活跑太久 → 先提醒它汇报，再中断重派一次，还不行就停下来找你（你回话它接着做，这里直接叫停）")
    slow = ch.say("回溯一遍全年订单（很慢）")
    e.receive(slow)
    _until(lambda: any(i["action"] == "escalate" for i in wd.incidents), 15)
    for i in wd.incidents:
        say(f"  看门狗 → {i['detail']}")
    tid = max(e.tickets)
    e.receive(ch.say(f"#{tid} 算了，不用做了"))
    wait(e)

    say("\n== 14 §6 一句话修正看门狗：不进总管，程序解析、限幅后生效")
    e.receive(ch.say("看门狗：单次执行最长 1 小时，最多重派 1 次"))
    e.receive(ch.say("看门狗：现在的设置"))
    time.sleep(0.3)
    wd.stopped.set()

    say("\n== 看板"); [say(x) for x in e.board()]
    say("\n== 统计", e.stats)
    return e, ch


if __name__ == "__main__":
    main()
