@echo off
cd /d "%~dp0"
.venv\Scripts\python.exe traducir_en_vivo.py %*
pause
