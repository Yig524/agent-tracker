@echo off
chcp 65001 >nul
cd /d "%~dp0"
for /f "usebackq delims=" %%i in (`python -c "import sys, os; p = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe'); print(p if os.path.exists(p) else sys.executable)"`) do set "PYW=%%i"
if defined PYW (
    start "" "%PYW%" "%~dp0app.py"
) else (
    start "" python "%~dp0app.py"
)
