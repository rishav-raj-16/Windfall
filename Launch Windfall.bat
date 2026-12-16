@echo off
setlocal
set "ROOT=%~dp0"
if exist "%ROOT%.venv\Scripts\pythonw.exe" (
    start "" "%ROOT%.venv\Scripts\pythonw.exe" "%ROOT%scripts\windfall_gui_entry.py"
    exit /b 0
)
if exist "%ROOT%dist\Windfall\Windfall.exe" (
    start "" "%ROOT%dist\Windfall\Windfall.exe"
    exit /b 0
)
echo Windfall environment not found. Run: python -m venv .venv ^&^& .venv\Scripts\pip install -e ".[ui,voice]"
pause
