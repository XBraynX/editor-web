@echo off
cd /d "%~dp0"
echo Iniciando aplicacion web de Subtitulos SRT...
".\venv\Scripts\python.exe" web_app.py --open
pause
