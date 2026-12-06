@echo off
chcp 65001 >nul
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\opcsuperagent-agent.lnk" >nul 2>&1
for /f "tokens=5" %%p in ('netstat -ano ^| findstr "127.0.0.1:8793" ^| findstr LISTENING') do taskkill /F /PID %%p >nul 2>&1
echo 已停止 opcsuperagent 执行端，并取消了开机自启。
pause
