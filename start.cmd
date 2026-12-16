@echo off
cd /d "%~dp0"
set PYX=python
where py >nul 2>nul && set PYX=py
:again
%PYX% start.py
if errorlevel 75 (set AIC_RESTART=1& goto again)
if errorlevel 1 pause
