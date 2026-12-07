@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m streamlit run app.py --server.runOnSave=true
) else (
    python -m streamlit run app.py --server.runOnSave=true
)

if errorlevel 1 (
    echo.
    echo PharmaCare stopped with an error.
    pause
)
