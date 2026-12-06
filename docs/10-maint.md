# 维护系统：在面板上管服务器的文件和数据

面板“维护”页（`https://youai888.top/opc/panel/` → 维护）管的是 youai888 这台云服务器本身：盘还剩多少、哪个目录吃空间、日志里写了什么、哪些旧文件可以清掉，以及服务器上所有数据库的大小和备份。

| 页 | 能做什么 |
|---|---|
| 磁盘 | 系统盘用量、各目录占用、Docker 占用、systemd 日志、回收站大小；“找一找”列出 ≥ 100 MB 的大文件 |
| 文件 | 浏览可管理的目录；看文本文件（日志可以直接看末尾）、下载、移进回收站；“算各子目录大小” |
| 数据库 | 自动发现 Postgres（docker）、Redis（docker）、SQLite；看大小、表、行数；一键备份 |
| 备份 | `/var/backups/opc` 里的备份：下载、移进回收站 |
| 回收站 | 恢复到原位置（原权限、原属主）；彻底删除 |
| 操作记录 | 每一次移动、恢复、彻底删除、备份、下载，包括被拒的 |

## 为什么要一个“维护助手”

中台以普通用户 `opc` 运行，看不到 `/opt`、`/root`，也调不了 docker。直接让中台用 root 跑，等于把整台服务器交给一个挂在公网上的网页。

所以中间加了一层：**维护助手** `scripts/opc_maint.py`，部署时装成 `/usr/local/sbin/opc-maint`，归 root 所有。sudoers 只放行这一个命令：

```
opc ALL=(root) NOPASSWD: /usr/local/sbin/opc-maint
```

中台能做的事 = 助手允许的事。规矩写在助手里，不靠中台或网页自觉：

1. **只能碰白名单目录**：`/opt` `/srv` `/var/www` `/root` `/home` `/var/log` `/var/backups/opc` `/tmp`（可以移进回收站），`/etc` `/var/lib`（只能看）。路径先解析符号链接再判断，用 `..` 或链接都跳不出去。
2. **受保护的文件只显示名字**：口令、私钥、`.env`、sudoers、`/etc/opcsuperagent/env`、`.ssh`、`/var/lib/docker`……不能看、不能下载、不能移走。里面有受保护文件的目录也不能整体移走。
3. **没有“删除”**：删 = 移进回收站（`/var/backups/opc/.trash`），记下原路径、权限和属主，能原样放回。确认要输入文件名。只有在回收站里“彻底删除”才真删，也要再输一次名字。
4. **正被用着的不让移**：运行中的 systemd 服务的工作目录、docker 容器挂载的目录，以及它们的上级目录，都移不走（防止把线上项目弄挂）。在用的目录里单个旧文件（比如旧日志）可以移。
5. **数据库只读**：只跑助手里写死的查询（库大小、表、行数），网页传不进 SQL；能备份，不能改数据，不能从网页恢复。
6. **看文件时打码**：像 `password=…`、`api_key: …`、`postgres://user:密码@…` 这样的值显示成 `***`。下载给的是原文件。
7. **都记下来**：`/var/log/opc-maint.log`，一行一条 JSON（时间、操作、对象、成功还是被拒、谁）。

面板接口本身要口令（`OPC_OWNER_TOKEN`），和面板其他页一样。

## 维护页**不**做的事

- 不清理 Docker 镜像、不清 systemd 日志、不改任何文件内容、不上传。需要时在服务器上手动执行：
  ```bash
  sudo docker image prune          # 清没用到的镜像（先看“磁盘”页 Docker 的“可回收”）
  sudo journalctl --vacuum-size=500M
  ```
- 不从备份恢复数据库。恢复会覆盖线上数据，要在服务器上手动做：
  ```bash
  # Postgres（.dump）：先恢复到一个新库核对，再决定要不要替换
  sudo docker exec -i <容器> createdb -U <用户> restore_check
  sudo docker exec -i <容器> pg_restore -U <用户> -d restore_check < /var/backups/opc/pg-....dump
  # SQLite（.db）：停掉对应服务，替换文件，再启动
  # Redis（.rdb）：停容器，把文件拷成 /data/dump.rdb，再启动
  ```
- 旧备份不会自动删。不要了就在“备份”页移进回收站。

## 改白名单

助手有内置默认值。要改的话，在电脑上建 `opc-config\server\maint.json`，下次部署会装到 `/etc/opc-maint/maint.json`（只有 root 能读写）：

```json
{
  "roots": [
    {"path": "/opt", "mode": "rw", "label": "项目程序"},
    {"path": "/data", "mode": "ro", "label": "数据盘"}
  ],
  "protected": ["/opt/youai/keys", "/opt/youai/keys/*"],
  "sqlite": ["/var/lib/opcsuperagent/opcsuperagent.db"]
}
```

写了 `roots` 或 `protected` 就是**整体替换**默认值，不是追加。默认值见 `scripts/opc_maint.py` 顶部的 `DEFAULTS`。

## 排查

- 面板说“维护助手还没装好”：重新跑 `部署到服务器.bat`，看第 3b 步的输出。
- 在服务器上手动试：`echo '{"op":"ls","path":"/opt"}' | sudo -u opc sudo -n /usr/local/sbin/opc-maint`
- 某个数据库读不到：“数据库”页顶上会写原因，一般是容器里的用户名不对或者 Redis 设了密码。
