@echo off
setlocal
cd /d "%~dp0"

if not exist "venv\Scripts\python.exe" (
    echo [ERROR] No se encontro el entorno virtual en "%~dp0venv".
    echo Crea uno ejecutando:
    echo   python -m venv venv
    echo   venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)

call "venv\Scripts\activate.bat"
echo Iniciando Subtitulos SRT Studio...
python main.py
if errorlevel 1 (
    echo.
    echo La aplicacion finalizo con un error.
    pause
)
