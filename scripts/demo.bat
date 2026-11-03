@echo off
title opcsuperagent demo
cd /d "%~dp0.."
set PY=python
where py >nul 2>nul && set PY=py -3
echo Open http://127.0.0.1:8797/ in your browser. Ctrl+C to stop.
%PY% -m opcsuperagent panel-demo
pause
