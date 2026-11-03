@echo off
title opcsuperagent
cd /d "%~dp0.."
set PY=python
where py >nul 2>nul && set PY=py -3
%PY% -m opcsuperagent start
pause
