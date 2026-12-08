@echo off
chcp 65001 >nul
cd /d "%~dp0"
title opcsuperagent 部署到服务器
echo ============================================================
echo  把 opcsuperagent 云端（聊天、面板、说明）部署到 youai888 服务器，并下线旧中台。
echo  全程只需要你输入服务器密码（会问两次）。
echo ============================================================
if not exist "opc-config\server\opc.env" (echo 缺少 opc-config\server\opc.env（口令文件），请找 cc 生成 & pause & exit /b 1)
set "TARGET=youai888"
if not exist "%USERPROFILE%\.ssh\youai888_deploy" (
  set "SRVUSER=root"
  set /p "SRVUSER=服务器登录用户名（直接回车 = root）："
)
if not exist "%USERPROFILE%\.ssh\youai888_deploy" set "TARGET=%SRVUSER%@youai888.top"
if exist "opc-config\server\opcsuperagent" rmdir /s /q "opc-config\server\opcsuperagent"
rem 只传公开仓库里该有的东西；本机运维文件（日志、盘点、令牌说明、portal）不上服务器。
if exist "opc-config\server\app" rmdir /s /q "opc-config\server\app"
robocopy "%~dp0." "%~dp0opc-config\server\app" /E /XD opc-config opc-data .git __pycache__ _to_delete portal /XF "部署到服务器.bat" "安装执行端.bat" "卸载执行端.bat" run_agent.pyw *.txt *.log *.bak-* *.cfg 10-agent-tokens.md "服务器登录.bat" "盘点服务器.bat" "盘点工具接口.bat" "部署门户.bat" "部署统一接口.bat" /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 (echo 打包失败，截图给 cc & pause & exit /b 1)
echo.
echo [1/2] 上传部署包……（第一次连接会自动信任服务器）
scp -o StrictHostKeyChecking=accept-new -r "%~dp0opc-config\server" %TARGET%:/tmp/opc-deploy
if errorlevel 1 (echo. & echo 上传失败：检查用户名和密码，或者截图给 cc & pause & exit /b 1)
echo.
echo [2/2] 在服务器上安装……
ssh -o StrictHostKeyChecking=accept-new -t %TARGET% "sudo bash /tmp/opc-deploy/deploy_opc.sh; rm -rf /tmp/opc-deploy"
echo.
echo 完成。接下来双击“安装执行端.bat”，让这台电脑开始接活。
pause
