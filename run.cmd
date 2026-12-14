@echo off
cd /d "%~dp0"
.venv\Scripts\python -m uvicorn app.main:app --env-file .env --port 8123
