@echo off
title opcsuperagent setup
cd /d "%~dp0.."
set PY=python
where py >nul 2>nul && set PY=py -3
%PY% -m opcsuperagent setup
echo.
echo Next: double-click scripts\start.bat
pause
