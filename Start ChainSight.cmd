@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Follow the Python setup in README.md first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" manage.py migrate --noinput
if errorlevel 1 (
    pause
    exit /b 1
)
echo ChainSight at http://127.0.0.1:8000/
echo Design comparison at http://127.0.0.1:8000/comparison/
".venv\Scripts\python.exe" manage.py runserver 127.0.0.1:8000
if errorlevel 1 pause
