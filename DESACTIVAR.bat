@echo off
cd /d "%~dp0"
.venv\Scripts\python.exe iniciar.py --detener
timeout /t 4 >nul
