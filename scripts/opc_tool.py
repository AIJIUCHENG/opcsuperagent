"""执行器调工具箱的启动脚本：不依赖 pip 安装、也不依赖当前目录。
用法（执行端会把完整命令写进工单提示词）：python scripts/opc_tool.py [--config 配置目录] tool 名字 --参数 值 --ticket 工单号"""
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from opcsuperagent.__main__ import main  # noqa: E402

argv = sys.argv[1:]
if "--config" not in argv:                  # 没写配置目录：用仓库里的 opc-config（不依赖当前目录）
    argv = ["--config", os.path.join(HERE, "opc-config")] + argv
sys.exit(main(argv))
