@echo off
cd /d "%~dp0"
rem usage: run.cmd [host]   host 0.0.0.0 = reachable from other PCs on the LAN
set H=%1
if "%H%"=="" set H=127.0.0.1
.venv\Scripts\python -m uvicorn app.main:app --env-file .env --host %H% --port 8123
