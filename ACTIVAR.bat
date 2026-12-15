@echo off
cd /d "%~dp0"
set HF_HUB_DISABLE_SYMLINKS_WARNING=1
.venv\Scripts\python.exe iniciar.py || (pause & exit /b 1)
timeout /t 5 >nul
