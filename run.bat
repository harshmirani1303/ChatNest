
@echo off

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment...
    py -m venv .venv
)

call ".venv\Scripts\activate.bat"

python -m pip install --upgrade pip

pip install -r requirements.txt

echo.
echo =====================================
echo          CHATZ IS STARTING
echo =====================================
echo.
echo Open http://127.0.0.1:5000
echo.

python app.py

pause
