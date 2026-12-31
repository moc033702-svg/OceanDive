@echo off
setlocal
cd /d "%~dp0"

echo [OceanDive] Building standalone OceanDive.exe with PyInstaller...
if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
) else if exist "..\.venv\Scripts\python.exe" (
    set "PY=..\.venv\Scripts\python.exe"
) else (
    set "PY=python"
)

"%PY%" -m pip install pyinstaller mss
set "ICON_ARG="
if exist "assets\oceandive.ico" set "ICON_ARG=--icon=assets\oceandive.ico"

if exist "windows\miniskydive_win.py" (
    set "ENTRY=windows\miniskydive_win.py"
) else (
    set "ENTRY=miniskydive_win.py"
)

"%PY%" -m PyInstaller --noconfirm --clean --noconsole --onefile --name OceanDive %ICON_ARG% "%ENTRY%"
echo [OK] Standalone executable ready at dist\OceanDive.exe
