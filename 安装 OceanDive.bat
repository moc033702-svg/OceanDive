@echo off
rem Thin wrapper: run the real OceanDive installer from the repository root.
rem ASCII only on purpose; windows\install_windows.bat switches to codepage 65001 itself.
cd /d "%~dp0"
call "windows\install_windows.bat"
