@echo off
setlocal
cd /d "%~dp0"

if not exist "venv\Scripts\python.exe" (
    echo [ERROR] No se encontro el entorno virtual en "%~dp0venv".
    pause
    exit /b 1
)

call "venv\Scripts\activate.bat"
echo Iniciando Editor Web de Video (MP4 / MOV)...
python editor_web.py --open
if errorlevel 1 pause
