@echo off
setlocal
cd /d "%~dp0"
set "PY=python"
if exist "D:\Programs\anaconda\envs\ias\python.exe" set "PY=D:\Programs\anaconda\envs\ias\python.exe"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
"%PY%" -B run_table_audit.py --example
if errorlevel 1 pause
