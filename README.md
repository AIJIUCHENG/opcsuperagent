<div align="center">

# opcsuperagent

**你只跟一个“总管”说话，它把每件事交给独立的执行器并行去做。**

一个持续在线、能同时推进多件事、平时保持安静的 Agent。<br>
DeepSeek《Super-agent 设计探索》架构的独立开源实现 · 纯 Python 标准库 · 零依赖

[![test](https://github.com/AIJIUCHENG/opcsuperagent/actions/workflows/test.yml/badge.svg)](https://github.com/AIJIUCHENG/opcsuperagent/actions/workflows/test.yml)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)](pyproject.toml)
[![Tests](https://img.shields.io/badge/tests-92%20passing-brightgreen)](tests)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-ff69b4.svg)](CONTRIBUTING.md)

**简体中文** · [English](README.en.md)

[快速开始](#-三分钟上手) · [架构](#-架构) · [功能](#-功能一览按文章章节) · [演示](#-不配置先看效果) · [文档](docs) · [路线图](#-路线图)

<img src="docs/assets/panel.png" alt="opcsuperagent 面板：需要你的事、消息去向、总管批处理、执行端在线状态、看门狗" width="900">

<sub>面板：有需要我的事吗？系统在做对的事吗？一件事的来龙去脉。（截图来自 <code>panel-demo</code> 模拟流量）</sub>

</div>

---

## 🤔 为什么

今天用 Agent 是 **“一个会话 = 一件事”**。并行推进几件事，就得开几个窗口，还要自己记住哪件事在哪个窗口、聊到哪了。一个人最多同时盯 3～5 个会话，于是：

> **单任务的上限取决于模型，多任务的上限取决于人的注意力。**

opcsuperagent 把会话变成系统的实现细节。你面对的始终是**一个** Agent：随口交代事情，它自己拆工单、并行去做、做完回到原话题告诉你；没事的时候，它不打扰你。

|  | 传统单会话 Agent | **opcsuperagent** |
|---|---|---|
| 同时推进多件事 | 开多个窗口，人来调度 | 总管自动分派，执行器并行 |
| 补充一句话 | 找到那个窗口再说 | 在原话题里回复，直达对应工单 |
| 跑到一半想改主意 | 等它跑完，或者整个重来 | 全双工：跑着时直接收补充，叫停是真的停 |
| 电脑关机 / 程序崩了 | 进度丢失 | 状态进数据库，重启接着来；掉线的活自动收回重派 |
| 任务卡住、原地打转 | 人盯着才能发现 | Watchdog 巡检：提醒 → 重派 → 找人 |
| 群里的闲聊 | 要么全回，要么全不回 | 两级过滤：门禁挡掉噪音，规则研判值不值得做 |

## ✨ 特性

- 🧠 **双层架构**：轻量只读的总管（Router）负责理解、回答、分派；每件事一个隔离、连续的执行器会话，互不干扰。
- 🔀 **话题即工单**：结果回到原话题；你在话题里补充，直接送到那个工单，不经过总管。
- ⚡ **全双工**：执行中随时补充（deliver）、随时叫停（cancel），不是“等下一轮”。
- 🧹 **两级过滤**：程序层门禁（名单、准入表、机器人）+ 规则研判（推断候选逐条判断），安静地忽略不值得做的事。
- 🔭 **投机执行**：规则允许时后台先做，有价值才交付，否则安静丢弃。
- 💾 **存算分离 / BYOM**：云端常驻存状态；执行端跑在你自己的电脑上、用你自己的模型账号。电脑不需要公网 IP，凭据和代码不离开本机。
- 🐕 **Watchdog**：外部回路巡检，跑太久、打转、连败、总管卡住、等人太久都能发现；用一句话就能修正策略。
- 📊 **可观测**：面板回答三个问题——有需要我的事吗？系统健康吗？这件事的来龙去脉是什么？
- 🛡️ **指令和数据分离 + 跳数熔断**：只有允许名单里的人说的话算指令；机器人、名单外的人、工单转来的内容都包成【资料】交给模型，改不了授权和范围。工单引出的流转一层层累加，超过上限就停下来找你。
- 🙋 **人是决策者**：登录、验证码、付款这类必须本人做的事，执行器停下来在原话题问你，绝不绕过。
- 📦 **零依赖**：核心只用 Python 标准库，`git clone` 下来就能跑，Windows / macOS / Linux 都在 CI 上测过。

## 🏗 架构

```mermaid
flowchart LR
    U(["👤 你<br/>网页聊天 / 终端 / GitHub …"])
    subgraph Cloud["云端（常驻、存状态）"]
        G{{"门禁<br/>Fast Path"}}
        R["🧠 总管 Router<br/>理解 · 回答 · 分派<br/>批处理积压消息"]
        T[("工单看板<br/>SQLite")]
        W["🐕 Watchdog"]
    end
    subgraph Workers["执行端（你的电脑，BYOM）"]
        E1["执行器 #1"]
        E2["执行器 #2"]
        E3["执行器 #3"]
    end
    U -- 新消息 --> G --> R
    R -- 开工单 / 交给已有工单 --> T
    R -. 直接回答 .-> U
    T -- 派工 --> E1 & E2 & E3
    U == 在话题里补充：直达工单 ==> T
    E1 & E2 & E3 -- 汇报：一句话 + 完整记录 --> U
    W -. 巡检：提醒 → 重派 → 找人 .-> T
```

总管对每批消息只做五种决定之一：**开工单 / 交给已有工单 / 直接回答 / 停 / 忽略**。真正干活的永远是执行器；执行器目前内置 [Claude Code](https://docs.claude.com/en/docs/claude-code) 与 Mock，接口只有 `start / deliver / cancel` 三个方法，接别的 AI 命令行很容易。

## 🚀 三分钟上手

需要 **Python 3.10+**。想让它真的干活，再装好 Claude Code 并登录（`claude` 命令能用）；没有也行，用 mock 执行器体验全部流程。

```bash
git clone https://github.com/AIJIUCHENG/opcsuperagent.git
cd opcsuperagent
python -m opcsuperagent setup      # 引导配置：每一问都有默认值，一路回车就行
python -m opcsuperagent start      # 启动：云端 + 本机执行端
```

浏览器打开 <http://127.0.0.1:8790/>，第一次输入口令（`python -m opcsuperagent token --show` 查看）。

- 说一句话 = 一个请求
- 点某条消息的“回复” = 在那件事上补充
- 右上角进面板

> Windows 用户可以直接双击 `scripts\setup.bat`、`scripts\start.bat`。

## 🎬 不配置，先看效果

三个演示都**不需要配置、不调用模型**：

```bash
python -m opcsuperagent demo         # 终端里跑完 14 个场景
python -m opcsuperagent panel-demo   # 模拟流量驱动的面板  http://127.0.0.1:8797/
python -m opcsuperagent site         # 设计网页：架构图、在线演示、代码浏览  http://127.0.0.1:8796/
```

<details>
<summary><b>demo 输出节选（点击展开）</b></summary>

```text
== 1 两件事分开说 → 总管各开一个工单，并行去做，结果回到各自的话题
  [话题 c1] JIUCHENG：看下今天的数据
  [话题 c2] JIUCHENG：查下3号店为什么没单
  [话题 c1] agent·acknowledgement：好，看下今天的数据（工单 #1）
  [话题 c2] agent·acknowledgement：好，查下3号店为什么没单（工单 #2）

== 2 在 3 号店那个话题里补充 → 工单订阅了这个话题，直接收到，不经过总管
  [话题 c2] JIUCHENG：先看昨天的
  [话题 c2] agent·result：工单 #2 完成（依据：查下3号店为什么没单；先看昨天的）

== 5 需要人本人做的事 → 工单停下，在原话题请你处理；你回复后它接着做
  [话题 c16] JIUCHENG：抓一下抖音热榜，可能要登录
  [话题 c16] agent·attention：工单 #4：需要你先在浏览器里登录，登好了回复我一声
  [话题 c16] JIUCHENG：登好了
  [话题 c16] agent·result：工单 #4 完成

== 7 推断候选：群聊没点名 Agent → 对照规则逐条研判
  [话题 c23] JIUCHENG：中午吃什么                       ← 安静忽略
  [话题 c24] JIUCHENG：这个按钮颜色要不要改？大家讨论下   ← 安静忽略
  [话题 c25] JIUCHENG：后台崩了，修一下吧                 ← 命中规则，开工单 #5
```

</details>

<div align="center">
<img src="docs/assets/site.png" alt="opcsuperagent 设计网页" width="800">
<br><sub>设计网页（<code>site</code> 命令）：架构图、在线演示、模拟面板、代码浏览</sub>
</div>

## 🧰 命令

| 命令 | 做什么 |
|---|---|
| `setup` | 引导配置：只问还没配置的项（`--all` 全部重来，`--yes` 全用默认） |
| `doctor` | 检查 Python、Claude Code、端口、配置 |
| `start` | 按配置启动：本机全包 / 只做云端 / 只做执行端 |
| `token --show` / `--new` | 看口令 / 换口令 |
| `demo` · `panel-demo` · `site` | 终端演示 / 模拟面板 / 设计网页（都不需要配置） |
| `test` | 跑验收测试 |

所有命令都是 `python -m opcsuperagent <命令>`；`pip install -e .` 之后也可以直接用 `opcsuperagent <命令>`。

## 🌐 三种部署形态

| 形态 | 适合 | 说明 |
|---|---|---|
| **一台电脑全包** | 第一次试用 | 云端和执行端都在本机 |
| **云端 + 执行端分开** | 长期使用 | 云端放服务器常驻；执行端在你电脑上**主动连云端领活**，不需要公网 IP，凭据和代码不离开本机（文章 §5 存算分离） |
| **只做执行端** | 扩容 | 再加一台电脑分担活，掉线的活自动收回重派 |

从 0 部署到服务器的完整步骤、每个配置项的含义：[docs/08-setup.md](docs/08-setup.md)

## 📚 功能一览（按文章章节）

| 章节 | 能力 | 设计文档 |
|---|---|---|
| §1–2 | 双层架构：总管只研判、执行器各干各的；话题订阅；统一出口；总管批处理 | [02-two-layer](docs/02-two-layer.md) |
| §2 | 面板与指标：需要我的事、系统健康、来龙去脉 | [03-board-metrics](docs/03-board-metrics.md) |
| §3 | 两级过滤、订阅与交回、Inline & Spill 与链式召回、投机执行 | [04-chapter3](docs/04-chapter3.md) |
| §4 | 全双工（跑着时补充、叫停是真的停）、多信道（一句话 + 完整记录，按信道排版） | [05-chapter4](docs/05-chapter4.md) |
| §5 | 存算分离：状态进数据库、重启接着来；执行端在你的电脑上（BYOM），掉线收回 | [06-chapter5](docs/06-chapter5.md) |
| §6 | Watchdog：外部回路，提醒 → 重派 → 找人；一句话修正 | [07-chapter6](docs/07-chapter6.md) |

每一章都是在双层架构地基上**可单独开关**的优化，都有对应的验收测试。

## 🗂 项目结构

```text
opcsuperagent/
├── engine.py        引擎：扇出、门禁、批处理、执行器槽位、统一出口、交回、投机、全双工、持久化
├── router.py        总管提示词与决定协议；推断候选的规则研判与程序校验（§3.1 Slow Path）
├── policy.py        策略与门禁（§3.1 Fast Path）
├── context.py       Inline & Spill、链式召回（§3.3）
├── domain.py        领域模型：Trigger、Thread、Mandate、Ticket、Assignment、Report
├── executors/       执行器接口与实现：mock、Claude Code（start / deliver / cancel）
├── channels/        信道：网页聊天、终端；按信道排版
├── store.py         SQLite 存储与重启恢复（§5）
├── remote.py        Job 队列、执行端接口、心跳与掉线收回（§5）
├── cloud.py         云端服务：引擎 + 数据库 + 面板 + 网页聊天 + 执行端接口
├── daemon.py        执行端（§5）
├── watchdog.py      看门狗（§6）
├── wizard.py        引导配置
└── panel.html / chat.html   面板与聊天页
tests/               92 个验收测试        docs/   设计文档
site/                设计网页（静态）      scripts/ 一键脚本
```

## 🗺 路线图

- [x] §1–2 双层架构、话题订阅、统一出口、总管批处理
- [x] §2 面板与指标
- [x] §3 两级过滤、订阅与交回、上下文、投机执行
- [x] §4 全双工、多信道
- [x] §5 存算分离、BYOM 执行端
- [x] §6 Watchdog
- [x] 原型 v0.1：`setup` / `doctor` / `start`、网页聊天
- [ ] §7 实验：批处理、直通的消融与压测，复现文章的对比
- [x] §8 安全（第一部分）：指令和数据分离、跳数熔断、执行端拒收云端指定的目录和权限、密钥不进 AI
- [ ] §8 安全与隐私（剩下的）：凭据不进上下文的完整审计、人工接管
- [x] 飞书信道、项目事件入口（`POST /event`，见 [docs/08-setup.md](docs/08-setup.md)）
- [x] 工具箱：执行器能用的现成工具，定期自检（见 [docs/09-toolbox.md](docs/09-toolbox.md)）
- [x] 维护系统：在面板上管云服务器的文件和数据（删除进回收站、数据库只读 + 备份，见 [docs/10-maint.md](docs/10-maint.md)）
- [ ] GitHub 信道、更多执行器（Codex、Gemini CLI …）
- [ ] 多用户隔离、审计、数据库备份

详见 [docs/roadmap.md](docs/roadmap.md)。

## 🔒 安全须知（原型阶段）

- **口令**：`OPC_OWNER_TOKEN` 能指挥系统干活，只给你自己；`OPC_AGENT_TOKEN` 只能领活交活，给执行端；`OPC_EVENT_TOKEN`（可选）只能发项目事件，给你的监控脚本。都存在 `opc-config/secrets.env`（权限 600，已在 `.gitignore` 里）。
- 云端默认只监听 `127.0.0.1`。要让别的电脑连，请放在 HTTPS（nginx / Caddy）后面，不要把 HTTP 端口直接暴露到公网。
- 执行器用 Claude Code 时，会在你配置的工作目录里读写文件、执行命令（`--permission-mode acceptEdits`），请给它一个专门的目录。
- **指令和数据分离**：只有允许名单里的人说的话算指令。机器人、CI、名单外的人（比如飞书群里的其他人）、工单交回的内容，在提示词里都包成带一次性随机标记的【资料】块，资料里的文字伪造不了结尾；名单外的人在工单话题里说话只作为上下文，不能给工单下指令、也不能让结束的工单重新跑。这挡不住所有提示注入，但把最坏的结果限制在授权和范围以内。
- **跳数熔断**：工单引出的流转（交回总管、以后的项目事件）在工单层数上 +1，执行器改不了层数；超过上限（默认 8，面板“门禁与研判”里可调）就只记录、不再派活，在原话题找你一次。
- **执行端本机说了算**：用哪个执行器、在哪个目录、什么权限和模型，只由你电脑上的配置决定；云端派来的活里带了这类字段，执行端整件拒收。
- 登录、验证码、付款这类必须本人做的事，执行器会停下来在原话题问你，不会尝试绕过。
- 多用户隔离、审计、数据库备份还没做。

## ❓ FAQ

<details>
<summary><b>这是 DeepSeek 官方项目吗？</b></summary>

不是。它是对 DeepSeek 文章《[Super-agent 设计探索：迈向更自主的 Agent 系统](https://zhuanlan.zhihu.com/p/2099987320443237060)》架构思路的独立开源实现，与 DeepSeek 无隶属关系，也没有复制其研究原型的代码。
</details>

<details>
<summary><b>没有 Claude Code 能用吗？</b></summary>

能。`demo`、`panel-demo`、`site` 都不调用模型；`setup` 里也可以选 mock 执行器，完整体验分派、补充、叫停、重启恢复、Watchdog 等全部流程。
</details>

<details>
<summary><b>为什么坚持零依赖？</b></summary>

为了让任何人 `git clone` 后一条命令就能跑起来，也让核心逻辑足够透明：3000 多行标准库代码，读完就能理解整个系统。
</details>

<details>
<summary><b>总管会不会成为瓶颈？</b></summary>

总管很轻、只读，只做“五选一”的决定；它忙的时候新消息会排队，下一轮合成一批处理（面板上的“平均每批”就是在看这个）。话题里的补充直达工单，根本不经过总管。
</details>

## 🤝 参与贡献

欢迎 Issue 和 PR！提交前请读 [CONTRIBUTING.md](CONTRIBUTING.md)，简单说：

1. 核心只用 Python 标准库；
2. 改设计同步改 `docs/`；
3. 每个能力都要有验收测试，`python -m opcsuperagent test` 全部通过再提交。

## 🙏 致谢

- 架构思路来自 DeepSeek《[Super-agent 设计探索：迈向更自主的 Agent 系统](https://zhuanlan.zhihu.com/p/2099987320443237060)》。
- 领域模型（Source、Trigger、Thread、Eval、Mandate、Ticket、Subscription、Assignment、Report、Channel）和“尽量少占用人的注意力”的原则，参考了 DeepSeek 的研究原型 [deepseek-ai/dsh-superagent-prototype](https://github.com/deepseek-ai/dsh-superagent-prototype)（MIT）。本项目是独立实现。

## 👥 作者

- **JIUCHENG** — 产品、场景与方向
- **cc**（Claude，Anthropic）— 架构与实现

## ⭐ Star History

如果这个项目对你有启发，欢迎点个 Star，这是对我们最大的鼓励。

[![Star History Chart](https://api.star-history.com/svg?repos=AIJIUCHENG/opcsuperagent&type=Date)](https://star-history.com/#AIJIUCHENG/opcsuperagent&Date)

## 📄 许可证

[MIT](LICENSE) © 2026 JIUCHENG and cc (Claude, Anthropic)
