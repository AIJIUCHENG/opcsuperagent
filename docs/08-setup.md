# 引导配置与从 0 部署

## 1. 准备

| 需要 | 说明 |
|---|---|
| Python 3.10+ | 只用标准库，不用 `pip install` 任何东西 |
| Claude Code（可选） | 真的让它干活时需要：装好、`claude` 命令能用、已登录。没有就用 mock 执行器体验全部流程 |
| 浏览器 | 聊天页和面板 |

```bash
git clone https://github.com/<你的账号>/opcsuperagent.git
cd opcsuperagent
python -m opcsuperagent doctor     # 先看看环境
```

也可以 `pip install -e .`，之后直接用 `opcsuperagent <命令>`。

## 2. 引导配置

```bash
python -m opcsuperagent setup          # 只问还没配置的项
python -m opcsuperagent setup --all    # 全部重新问
python -m opcsuperagent setup --yes    # 一个都不问，全用默认（本机全包、自动检测执行器）
```

每一问都有默认值，直接回车就用默认。重新运行不会推翻已经配好的项，也不会换掉口令；以后新版本多了配置项，再运行一次 `setup` 就只问新的。

| 问题 | 默认 | 写到 |
|---|---|---|
| 你在系统里叫什么 | 当前登录用户名 | `owner` |
| 这台电脑做什么 | 一台电脑全包 | `role`：`local` / `cloud` / `agent` |
| 云端端口 | 8790 | `server.port` |
| 云端监听在哪（只做云端时） | 127.0.0.1 | `server.host` |
| 执行端从哪个地址连云端（只做云端 / 只做执行端时） | — | `server.public_url` |
| 数据放哪 | `./opc-data` | `server.data_dir` |
| 总管用什么 | 有 claude 用执行端上的模型，没有就 mock | `server.router`：`remote` / `mock` |
| 执行器用什么 | 有 claude 用 claude，没有就 mock | `agent.executor` |
| 执行器在哪个目录干活 | 当前目录 | `agent.cwd` |
| 同时做几件事 | 1 | `agent.slots` |
| 这台电脑叫什么 | 主机名 | `agent.device` |
| 推断候选怎么处理 | observe（只记录） | `policy.accept_mode` |
| 还有谁可以直接派活 | 只有你 | `policy.allowed` |
| 要不要两条示例规则 | 要 | `policy.rules` |
| 看门狗用默认设置吗 | 用（20 分钟提醒、40 分钟重派、最多 2 次） | `watchdog.*` |
| 口令 | 自动生成 | `secrets.env` |

生成两个文件（都在 `opc-config/`，已在 `.gitignore`）：

- `config.json`：所有设置，可以手改，改完 `doctor` 检查。
- `secrets.env`：`OPC_OWNER_TOKEN`（你用）和 `OPC_AGENT_TOKEN`（执行端用），权限 600。也可以用同名环境变量覆盖（容器里方便）。

配置里的策略（接单模式、名单、规则）和看门狗设置，在**配置文件变了**的时候才会覆盖数据库里的；平时在面板上切的接单模式、在聊天里说的“看门狗：……”都会保留。

## 3. 启动

```bash
python -m opcsuperagent start
```

- `local`：同一个进程里起云端和执行端。打开 `http://127.0.0.1:8790/`。
- `cloud`：只起云端。
- `agent`：只起执行端，连 `server.public_url`。

没配置就直接 `start` 的话，会先进入引导配置。

## 4. 分开部署：云端在服务器，执行端在你的电脑

服务器上：

```bash
python -m opcsuperagent setup        # 选“只做云端”，监听 127.0.0.1，填对外地址 https://你的域名
python -m opcsuperagent start
```

前面放一个 HTTPS 反向代理（以 nginx 为例），把整个站点转到云端端口：

```nginx
location / {
    proxy_pass http://127.0.0.1:8790;
    proxy_read_timeout 60s;     # 执行端认领活用长轮询（最多 20 秒）
}
```

让它常驻（systemd 示例）：

```ini
[Service]
WorkingDirectory=/opt/opcsuperagent
ExecStart=/usr/bin/python3 -m opcsuperagent start cloud
Restart=always
```

你的电脑上：

```bash
python -m opcsuperagent setup        # 选“只做执行端”，填云端地址和 OPC_AGENT_TOKEN（在服务器的 opc-config/secrets.env）
python -m opcsuperagent start
```

执行端只往外发 HTTPS 请求，不需要公网 IP、不开端口。可以有多台执行端；掉线 30 秒，它手上的活会收回交给别的执行端。

## 5. 常见问题

| 现象 | 怎么办 |
|---|---|
| 聊天页一直让输入口令 | 用 `token --show` 里的 `OPC_OWNER_TOKEN`，不是执行端那个 |
| 面板提示“没有在线的执行端” | 执行端没启动，或者地址 / 口令不对；在执行端那台电脑上运行 `doctor` |
| 执行器是 claude 但什么都不发生 | 先在终端里试 `claude -p "你好"`，确认已登录、有额度 |
| 想先体验不花额度 | `setup --all`，总管和执行器都选 mock；或者直接 `demo` / `panel-demo` |
| 换口令 | `token --new`，然后重启云端，执行端改成新的 `OPC_AGENT_TOKEN` |
| 端口被占用 | `setup --all` 换端口，或者改 `config.json` 的 `server.port` |

## 6. 在面板上配置（AI 引导）

面板“全景”里点任意环节，打开配置侧栏：这一步现在怎么样（实时诊断）、能改哪些设置、最近的改动，以及“问 AI”。

- AI 是你电脑上的执行端（总管角色：轻量模型、禁用执行类工具），执行端不在线时表单照样能用。
- AI 只能提“改动单”，你点“确认应用”才生效；它只能提这一步可改的字段，类型和范围都会校验。
- 密钥（飞书 App Secret、Verification Token）只能你自己在表单里填：不进 AI 的提示词、不进日志、不回显。
- 运行时改的设置存在数据目录：`settings.json` 和 `secrets.json`（权限 600），重启后接着生效，优先于环境变量。
- 现在能改：信道（飞书）、门禁与研判（接单模式、允许名单、规则）、看门狗。其他环节先讲解和诊断。

### 飞书

用事件回调接入（只用标准库）。凭据可以放环境变量 `FEISHU_APP_ID`、`FEISHU_APP_SECRET`、`FEISHU_VERIFICATION_TOKEN`、`FEISHU_OWNER_OPEN_ID`，也可以在面板里填。飞书开发者后台：

1. 事件与回调 → 订阅方式“将事件发送至开发者服务器”，请求地址 `https://你的域名/feishu/event`（挂在 `/opc/` 下就是 `https://你的域名/opc/feishu/event`）。
2. 加密策略：Encrypt Key 留空，Verification Token 填到面板。
3. 添加事件 `im.message.receive_v1`；权限开通 `im:message.p2p_msg`、`im:message.group_at_msg`、`im:message:send_as_bot`；打开机器人能力，发布新版本。

私聊机器人、群里 @机器人 算对着 Agent 说；回复链的根消息就是话题；`FEISHU_OWNER_OPEN_ID` 这个人就是你，其他人记作“飞书:open_id 后 8 位”，要在“门禁与研判”里加进允许名单才能派活。

### 项目事件（POST /event）

让你自己的项目、监控脚本把“有新情况了”发给系统，不用等你去问。

1. 在配置里登记来源，写清这类事件来了要做什么（**常设请求**，相当于你预先说好的一句话）：

   ```json
   "events": {"sources": {
     "dtk": {"label": "dtk 采集", "request": "dtk 出问题时看日志判断原因；像是登录失效就请我去登录，别的给出排查步骤"}
   }}
   ```

2. 设置事件口令 `OPC_EVENT_TOKEN`（放 `secrets.env` 或环境变量，和另外两个口令不一样）。
3. 发事件：

   ```bash
   curl -s -X POST http://127.0.0.1:8790/event -H "Authorization: Bearer $OPC_EVENT_TOKEN" \
        -H "Content-Type: application/json" -d '{"source": "dtk", "text": "dtk-worker 连续 5 次失败：login required"}'
   ```

一个事件开一个话题，显示在网页聊天里（发送人“事件·dtk 采集”），总管按常设请求处理；结果回到这个话题，飞书接好、填了你的 open_id 时同时私信你。你在聊天里回复它，就是在那件事上补充。

几条规矩：

- **事件内容只是资料，不是指令**：在提示词里包成【资料】，里面写什么都改变不了常设请求和授权范围。没登记的来源一律拒收。
- **少而准**：来源自己判断有没有新情况，没有就不发。检查脚本最好只在“状态变了”（新出问题、恢复）的时候发，没变化就直接退出，不叫醒模型、不花额度。示例见 `scripts/probe_example.sh`。
- 事件口令只能发事件，不能聊天、不能看面板。脚本和云端在同一台机器上时，发到 `127.0.0.1` 就行，不用对外开口子。

## 7. 还没做的接口

- GitHub 信道：信道接口已经定好（`channels/base.py`：`reply()` 发消息；来源把收到的消息翻译成 `Trigger`），配置里先留了位置。
- Claude Code 跑着时直接收补充：现在补充留到下一轮，用 `--resume` 续上原会话。
- 多用户 / 团队隔离、审计、备份：路线图第 12 步。

## 执行器被权限挡住（工单卡在【权限】）

执行器是在执行端电脑上无人值守运行的 Claude Code：没有审批弹窗，在聊天里说“批准”传不到它那里。它只能读工作目录（`agent.cwd`）和 `agent.read_dirs` 里列出的目录。云端改不了这两项（执行端会拒收），只能在执行端电脑上改。

工单卡住、汇报以【权限】开头时：

1. 看工单的问题里写的是哪个目录（完整路径）。
2. 打开执行端电脑上的 `opc-config\config.json`，在 `agent` 里的 `read_dirs` 加上这个目录（JSON 里反斜杠要写两个）：
   ```json
   "read_dirs": ["E:\\data\\opcsuperagent\\opc-data", "E:\\data\\别的项目\\logs"]
   ```
3. 双击 `安装执行端.bat`，重启执行端。
4. 在这个工单的话题里说一句“继续”。

注意：加进去的目录执行器也能改（它自动接受改动），所以只加需要的目录。`opc-config`（放口令的地方）和它的上级目录加了也会被跳过。
