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

## 6. 还没做的接口

- 飞书、GitHub 信道：信道接口已经定好（`channels/base.py`：`reply()` 发消息；来源把收到的消息翻译成 `Trigger`），配置里先留了位置。
- Claude Code 跑着时直接收补充：现在补充留到下一轮，用 `--resume` 续上原会话。
- 多用户 / 团队隔离、审计、备份：路线图第 12 步。
