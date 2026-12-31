@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0\.."
set "OD_ROOT=%CD%"
set "OD_I18N=%~dp0i18n"

echo [OceanDive] OceanDive Windows 10/11 Installer
rem OD_BOOTSTRAP_BEGIN
rem Probe by real `--version` STDOUT, never by exit code alone: WindowsApps alias stubs
rem (python.exe / py.exe) can print an error and still exit 0.
set "OD_PYBOOT="
set "OD_VENV_VIA_UV="

if exist ".venv\Scripts\python.exe" (
    for /f "tokens=1,2" %%A in ('.venv\Scripts\python.exe --version 2^>nul') do (
        if "%%A"=="Python" set "OD_KEEP_VENV=1"
    )
    if defined OD_KEEP_VENV set "OD_PYBOOT=.venv\Scripts\python.exe"
    if not defined OD_KEEP_VENV rmdir /s /q ".venv"
    set "OD_KEEP_VENV="
)
if exist ".venv" if not exist ".venv\Scripts\python.exe" rmdir /s /q ".venv"

if not defined OD_PYBOOT (
    for %%V in (3.12 3.11 3.13) do (
        for /f "tokens=1,2" %%A in ('py -%%V --version 2^>nul') do (
            if "%%A"=="Python" if "%%B"=="%%V" if not defined OD_PYBOOT set "OD_PYBOOT=py -%%V"
        )
    )
)

if not defined OD_PYBOOT (
    for /f "tokens=1,2" %%A in ('python --version 2^>nul') do (
        if "%%A"=="Python" if "%%B"=="3.12" set "OD_PYBOOT=python"
        if "%%A"=="Python" if "%%B"=="3.11" set "OD_PYBOOT=python"
        if "%%A"=="Python" if "%%B"=="3.13" set "OD_PYBOOT=python"
    )
)

if not defined OD_PYBOOT if exist "%APPDATA%\uv\python" (
    pushd "%APPDATA%\uv\python"
    for /d %%D in (cpython-3.12* cpython-3.11* cpython-3.13*) do (
        if not defined OD_PYBOOT if exist "%%D\python.exe" (
            for /f "tokens=1,2" %%A in ('"%%D\python.exe" --version 2^>nul') do (
                if "%%A"=="Python" set OD_PYBOOT="%%~fD\python.exe"
            )
        )
    )
    popd
)

if not defined OD_PYBOOT if exist "%LOCALAPPDATA%\Programs\Python" (
    pushd "%LOCALAPPDATA%\Programs\Python"
    for /d %%D in (Python312 Python311 Python313) do (
        if not defined OD_PYBOOT if exist "%%D\python.exe" (
            for /f "tokens=1,2" %%A in ('"%%D\python.exe" --version 2^>nul') do (
                if "%%A"=="Python" set OD_PYBOOT="%%~fD\python.exe"
            )
        )
    )
    popd
)

if not defined OD_PYBOOT (
    where uv >nul 2>nul
    if not errorlevel 1 set "OD_VENV_VIA_UV=1"
    if not defined OD_VENV_VIA_UV if exist "%USERPROFILE%\.local\bin\uv.exe" (
        set "OD_VENV_VIA_UV=1"
        set "PATH=%USERPROFILE%\.local\bin;%PATH%"
    )
)

if not defined OD_PYBOOT if not defined OD_VENV_VIA_UV (
    type "%OD_I18N%\installer_python_missing.txt"
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [..] Creating virtual environment .venv...
    if defined OD_VENV_VIA_UV (
        uv venv --python 3.12 .venv
    ) else (
        %OD_PYBOOT% -m venv .venv
    )
)

if not exist ".venv\Scripts\python.exe" (
    type "%OD_I18N%\installer_python_missing.txt"
    exit /b 1
)
rem OD_BOOTSTRAP_END

rem uv-created venvs may not include pip: bootstrap from bundled ensurepip wheels offline.
".venv\Scripts\python.exe" -m pip --version >nul 2>nul
if errorlevel 1 (
    echo [..] Bootstrapping pip into .venv via ensurepip...
    ".venv\Scripts\python.exe" -m ensurepip --upgrade
)

echo [..] Installing OceanDive brain + local SenseVoice ASR + Windows companion dependencies...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -e . mss
if errorlevel 1 (
    echo [ERROR] pip install failed. Check your network / Python version and run this script again.
    exit /b 1
)

echo [..] Installing Silero VAD ONNX weights ^(--no-deps: without the 2 GB PyTorch^)...
".venv\Scripts\python.exe" -m pip install --no-deps silero-vad
if errorlevel 1 (
    echo [WARN] optional silero-vad package install failed; bundled models\silero_vad.onnx will still be used.
    echo        Bundled MIT-licensed Silero ONNX weights ship in src\skydive_agent\models.
)

echo [..] Verifying local VAD...
".venv\Scripts\python.exe" -c "from skydive_agent.audio.vad import make_vad; from skydive_agent.config import load_config; print('[OK] Local VAD backend ready:', make_vad(load_config('config.toml').vad).backend_name)"
if errorlevel 1 (
    echo [ERROR] OceanDive could not be imported from .venv. Run this script again.
    exit /b 1
)

rem ---------------------------------------------------------------------------
rem Everything below is non-fatal: a failure prints a Chinese warning and the
rem installer keeps going. Chinese text lives in windows\i18n\*.txt (UTF-8) and is
rem printed with `type`, because Chinese bytes inside a .bat desync cmd's parser.
rem ---------------------------------------------------------------------------

rem 1) Pre-download the local speech models so the first launch is not silent.
type "%OD_I18N%\installer_models_progress.txt"
".venv\Scripts\python.exe" -c "from skydive_agent.audio.kws import resolve_kws_dir, ensure_kws_model; from skydive_agent.audio.asr import resolve_sensevoice_dir, ensure_sensevoice_model; k = ensure_kws_model(resolve_kws_dir()); s = ensure_sensevoice_model(resolve_sensevoice_dir()); print('[OK] local speech models ready:', k, s)"
if errorlevel 1 (
    type "%OD_I18N%\installer_models_failed.txt"
)

rem 2) List microphone inputs; warn when none are visible.
echo [..] Listing microphone input devices...
set "OD_MICS=%TEMP%\oceandive_mics_%RANDOM%.txt"
".venv\Scripts\python.exe" -m skydive_agent.cli mic --list-devices > "%OD_MICS%" 2>nul
if errorlevel 1 (
    type "%OD_I18N%\installer_mic_failed.txt"
)
type "%OD_MICS%"
set "OD_MICS_SIZE=0"
for %%A in ("%OD_MICS%") do set "OD_MICS_SIZE=%%~zA"
if "%OD_MICS_SIZE%"=="0" (
    type "%OD_I18N%\installer_mic_none.txt"
)
if exist "%OD_MICS%" del /q "%OD_MICS%" 2>nul

rem 3) Desktop shortcut -> windows\OceanDive.vbs with the OceanDive icon.
echo [..] Creating the desktop shortcut OceanDive.lnk ...
set "OD_VBS=%OD_ROOT%\windows\OceanDive.vbs"
set "OD_ICO=%OD_ROOT%\assets\oceandive.ico"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $lnk = $ws.CreateShortcut((Join-Path (Join-Path $env:USERPROFILE 'Desktop') 'OceanDive.lnk')); $lnk.TargetPath = $env:OD_VBS; $lnk.WorkingDirectory = $env:OD_ROOT; $lnk.IconLocation = $env:OD_ICO; $lnk.Description = 'OceanDive'; $lnk.Save()"
if errorlevel 1 (
    type "%OD_I18N%\installer_shortcut_failed.txt"
)

echo [OK] Installation complete! Double-click the OceanDive desktop shortcut or run windows\OceanDive.vbs.

rem 4) Next steps for the end user. No API key is needed to install.
type "%OD_I18N%\installer_next_steps.txt"
