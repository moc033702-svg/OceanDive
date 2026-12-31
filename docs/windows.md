# OceanDive for Windows 10/11 (x64)

> Platform companion to [README.md](../README.md). Repository: <https://github.com/moc033702-svg/OceanDive> · Releases: <https://github.com/moc033702-svg/OceanDive/releases/latest>.

OceanDive on Windows 10 / 11 (x64) is two pieces: a local Python brain (`src/skydive_agent`, listening on `127.0.0.1:8790`) and a Tk + Win32 floating-bar client (`windows/miniskydive_win.py`). Speech recognition (SenseVoiceSmall int8) and wake-word detection (sherpa-onnx KWS) run locally on CPU — no GPU and no ASR API key needed.

## Install

1. Unzip `OceanDive-win64.zip` (top-level folder `OceanDive/`).
2. Double-click **`安装 OceanDive.bat`** (calls `windows\install_windows.bat`):
   - probes Python 3.11 / 3.12 / 3.13 by real `--version` output (skipping WindowsApps stubs and Python 3.14), or uses `uv` to create a 3.12 venv, or prints `winget install Python.Python.3.12` and exits cleanly;
   - creates/repairs `.venv` (bootstraps pip via `ensurepip` when needed);
   - runs `pip install -e . mss`;
   - installs `silero-vad` with `--no-deps` (falls back to the bundled MIT-licensed `src/skydive_agent/models/silero_vad.onnx`);
   - verifies local VAD loads and pre-downloads KWS/SenseVoice models (non-fatal);
   - lists microphones and creates the `OceanDive.lnk` desktop shortcut.
3. Launch: double-click the **OceanDive** desktop icon or `windows\OceanDive.vbs` (bar runs under `pythonw` with no console; backend console minimized to taskbar); `windows\start_windows.bat` also works (keeps a minimized log window).

## First run & microphone

- First launch without an API key opens Settings once (skipped for local `127.0.0.1`/`localhost` keyless endpoints). Fill URL, model ID and API key, then click **Save & Apply**.
- Screen resolution is auto-detected; only **Longest edge** is optional to tune.
- Zip builds start with wake listening paused (`launch.args` = `--start-paused`); **hold Right Ctrl works immediately**. Click **Mic** once to enable 「小助手」 — your choice is remembered.
- Switch microphones under **Settings → General → Voice input → Microphone device** (click **Refresh** to rescan) — the change **reopens the mic stream immediately** without restarting.

## Run from source

```bat
git clone https://github.com/moc033702-svg/OceanDive.git
cd OceanDive
windows\install_windows.bat
windows\start_windows.bat
```

Useful flags (`windows\miniskydive_win.py --help`):

| Flag | Effect |
| :--- | :--- |
| `--url` | session WebSocket URL (defaults to the local brain) |
| `--start-paused` | start with wake listening paused (unless the user already chose otherwise) |
| `--owns-backend` | on Quit, also ask a self-spawned backend to shut down |

## Building the release

```bash
python scripts/package_dist.py --output-dir dist
```

Produces `dist/OceanDive-win64.zip` with top-level `OceanDive/`. The script patches `proactive_screen_watch = false` **in memory** (repo `config.toml` untouched), writes `launch.args`, requires `NOTICE` / `THIRD_PARTY_NOTICES.md` / `licenses/`, and asserts `.env`, `.env.local`, `settings.json`, `runs/`, `.venv` and caches never enter the archive.

## Windows-specific notes

- **Primary monitor only** — secondary monitors are neither seen nor clicked.
- **Elevated windows** (UIPI): use **Restart as admin** on the **Permissions** tab.
- **Microphone permission**: Windows Settings → Privacy & security → Microphone.
- **Local API has no login** — keep `[server] host = "127.0.0.1"`.
- **Licenses & credits**: see `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`, `licenses/`, and Settings → General → About & open-source licenses in the app.
