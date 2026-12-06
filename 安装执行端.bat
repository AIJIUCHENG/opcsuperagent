@echo off
chcp 65001 >nul
cd /d "%~dp0"
title opcsuperagent 安装执行端
echo 正在安装 opcsuperagent 执行端（开机自动在后台运行，没有窗口）……
echo.
for /f "delims=" %%i in ('python -c "import sys,os;print(os.path.join(os.path.dirname(sys.executable),'pythonw.exe'))"') do set "PYW=%%i"
if not exist "%PYW%" (echo 没找到 pythonw.exe：%PYW% & pause & exit /b 1)
python -c "import sys;sys.exit(0 if sys.version_info>=(3,10) else 1)" || (echo 需要 Python 3.10 以上 & pause & exit /b 1)
where claude >nul 2>&1 || (echo 没找到 claude 命令：先安装 Claude Code 并登录 & pause & exit /b 1)
if not exist "opc-config\secrets.env" (echo 缺少 opc-config\secrets.env（口令文件），请找 cc 生成 & pause & exit /b 1)
if not exist "opc-data\work" mkdir "opc-data\work"

echo [1/3] 停掉旧中台的接单程序……
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\onesuperHOT-worker.lnk" >nul 2>&1
for /f "tokens=5" %%p in ('netstat -ano ^| findstr "127.0.0.1:8791" ^| findstr LISTENING') do taskkill /F /PID %%p >nul 2>&1

echo [2/3] 检查配置……
python -m opcsuperagent doctor

echo [3/3] 放进开机启动并启动……
set "LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\opcsuperagent-agent.lnk"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK); $s.TargetPath=$env:PYW; $s.Arguments='\"%~dp0run_agent.pyw\"'; $s.WorkingDirectory='%~dp0'; $s.WindowStyle=7; $s.Save()"
if not exist "%LNK%" (echo 创建开机启动项失败 & pause & exit /b 1)
python "%~dp0opc-config\restart_agent.py" --force
echo.
echo 装好了：执行端已经在后台运行，以后开机登录会自动启动。
echo 打开 https://youai888.top/opc/ 开始用。运行日志：%~dp0opc-data\agent.log
pause
