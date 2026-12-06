"""在后台运行 opcsuperagent 执行端（没有窗口）。由“安装执行端.bat”放进开机启动；日志在 opc-data\\agent.log。"""
import datetime
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)
os.makedirs(os.path.join(HERE, "opc-data"), exist_ok=True)
log = open(os.path.join(HERE, "opc-data", "agent.log"), "a", encoding="utf-8", buffering=1)
sys.stdout = sys.stderr = log

lock = socket.socket()                     # 只允许一个执行端在跑：占住本机一个端口当锁
try:
    lock.bind(("127.0.0.1", 8793))
    lock.listen(1)                         # 监听着：在 netstat 里看得到是谁占着
except OSError:
    print(f"{datetime.datetime.now():%F %T} 已经有一个执行端在运行，这个退出")
    sys.exit(0)

if os.name == "nt":                        # 后台运行时，调用 claude 不弹黑窗口
    _Popen = subprocess.Popen

    class _NoWindow(_Popen):
        def __init__(self, *a, **k):
            k["creationflags"] = k.get("creationflags", 0) | 0x08000000   # CREATE_NO_WINDOW
            super().__init__(*a, **k)

    subprocess.Popen = _NoWindow

import json                                # noqa: E402
with open(os.path.join(HERE, "opc-data", "agent.pid"), "w", encoding="utf-8") as _f:   # 给重启脚本看：谁在跑、是不是新版本
    json.dump({"pid": os.getpid(), "version": 2, "started": f"{datetime.datetime.now():%F %T}"}, _f)
from opcsuperagent.__main__ import main    # noqa: E402

while True:                                # 开机时网络还没好、云端在重启：等一会儿再连
    print(f"\n{datetime.datetime.now():%F %T} 启动执行端", flush=True)
    try:
        main(["start"])
    except SystemExit as ex:
        print(f"{datetime.datetime.now():%F %T} 执行端退出：{ex}", flush=True)
    except Exception as ex:                 # noqa: BLE001
        print(f"{datetime.datetime.now():%F %T} 执行端出错：{ex!r}", flush=True)
    time.sleep(30)
