# OceanDive

**Local voice + vision desktop agent for Windows.** Call out 「小助手」 or hold Right `Ctrl` and speak: OceanDive looks at your screen, moves the mouse, clicks and types for you, and replies briefly with your PC's built-in voice.

<p>
  <strong>English</strong> &nbsp;|&nbsp; <a href="README.zh-CN.md">简体中文</a>
</p>

<p>
  <img src="https://img.shields.io/badge/License-Apache%202.0-475569?style=flat-square" alt="Apache-2.0" />
  <img src="https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.13-3776ab?style=flat-square&logo=python&logoColor=white" alt="Python 3.11–3.13" />
  <img src="https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-0078d4?style=flat-square&logo=windows11&logoColor=white" alt="Windows 10/11 x64" />
</p>

Repository: <https://github.com/moc033702-svg/OceanDive> · Issues: <https://github.com/moc033702-svg/OceanDive/issues>

---

## 60-second quickstart (four steps)

1. **Download**: grab **`OceanDive-win64.zip`** from [GitHub Releases](https://github.com/moc033702-svg/OceanDive/releases/latest) and unzip it (you get an `OceanDive/` folder).
2. **Install**: double-click **`安装 OceanDive.bat`** in that folder and wait for it to finish (roughly 3–10 minutes depending on network; installs dependencies, downloads local speech models and creates the **`OceanDive`** desktop shortcut).
   - The installer automatically finds **Python 3.11 / 3.12 / 3.13** (`py` launcher, `python` on PATH, uv-managed Python or standard python.org folders — skipping broken Microsoft Store `python.exe`/`py.exe` stubs and Python 3.14). If none is present, it prints a one-line install command (`winget install Python.Python.3.12`) — run that once and double-click again.
3. **Enter your API (3 fields only)**: double-click the **OceanDive** desktop icon. On first launch without a saved key, Settings opens automatically on the **「API 与模型」 / API & Model** tab. Fill:
   - **接口地址 / API base URL**: `https://api.deepseek.com/v1` (or any OpenAI-compatible endpoint that accepts images);
   - **模型名称 / Model ID**: a vision-capable model ID, e.g. `deepseek-flash` (or your own vision model);
   - **API 密钥 / API key**: your key (click **显示 / Show** to unmask; stored **only on your PC**).
   - Click **「保存并应用」 / Save & Apply** (bottom-right) — takes effect immediately, no restart.
   - **Screen width/height is auto-detected — nothing to type.** Only tune **最长边 / Longest edge** if you have a 4K screen and small buttons look blurry.
4. **Talk to it** (either way):
   - **Easiest**: **hold Right `Ctrl`** anywhere in Windows, say e.g. 「打开记事本」 ("open Notepad"), and **release** — local transcription takes ~0.15 s and the task starts (no wake word needed, works any time).
   - **Hands-free wake word**: click the **Mic** button on the floating bar once, say **「小助手」**, hear the **chime** and see the green **「我在听」 (listening)** badge, then give your command. Your Mic on/off choice is remembered across restarts.

> A simpler step-by-step Chinese user manual ships alongside as [使用说明.md](使用说明.md).

---

## What it is

OceanDive has two parts:

| Component | Location | Role |
| :--- | :--- | :--- |
| Brain (runtime) | `src/skydive_agent/` (Python package `skydive_agent`) | Local HTTP/WebSocket service on `127.0.0.1:8790`: screen capture, vision-LLM calls, action parsing, mouse/keyboard dispatch, safety gate |
| Floating-bar client | `windows/miniskydive_win.py` (Tk + Win32) | Bottom floating bar: status, text box, mic toggle, on-screen ink overlay, Chinese/English settings |

- **Speech recognition** (SenseVoiceSmall int8 ONNX) and **wake-word detection** (sherpa-onnx KWS `kws-zipformer-zh-en-3M`) run **locally on CPU — no GPU and no ASR API key needed**.
- **Vision decisions** go to the OpenAI-compatible vision LLM endpoint **you** configure (`config.toml` defaults to DeepSeek `https://api.deepseek.com/v1` + `deepseek-flash`; swap in any OpenAI-format endpoint that accepts image input).
- **Spoken replies** use Windows' built-in SAPI voices (offline, no extra key; can be muted in Settings).

> **Privacy**: when a task needs vision, full-screen screenshots are sent to the model endpoint you configured — only point it at an endpoint you trust. API keys stay on your own machine (`%LOCALAPPDATA%\MiniSkydive\settings.json` or your own `.env.local`). Neither this repository nor the release zip contains any API keys.

---

## Requirements

- **Windows 10 / 11, 64-bit**
- **Python 3.11, 3.12 or 3.13** (the installer creates an isolated `.venv`; it can also use `uv` to fetch CPython 3.12 automatically. Python 3.14 is not targeted yet because prebuilt ONNX/speech wheels may be unavailable)
- **A microphone** (allow desktop apps in Windows Settings → Privacy & security → Microphone)
- **Internet during install**: `pip install` plus pre-download of local models (**SenseVoice int8 ≈ 239 MB + KWS ≈ 15 MB**; KWS from GitHub Release with SHA-256 verification and a Hugging Face mirror fallback, ASR from `hf-mirror.com` with fallback to `huggingface.co`). A failed pre-download does not abort installation; first launch retries it.
- `silero_vad.onnx` (MIT license) is already bundled; no 2 GB PyTorch install is required.

---

## Detailed install

1. Unzip `OceanDive-win64.zip` (top-level folder `OceanDive/`).
2. Double-click **`安装 OceanDive.bat`** (calls `windows\install_windows.bat`). The installer:
   - probes for Python 3.11–3.13 **by real `--version` output** (never fooled by WindowsApps stubs that exit 0 on errors), creates or repairs `.venv`, and stops with a clear Python 3.12 install message if nothing suitable is found;
   - bootstraps `pip` via `ensurepip` when missing (works with `uv` venvs);
   - runs `pip install -e . mss`;
   - installs `silero-vad` with `--no-deps` (non-fatal; the bundled `src/skydive_agent/models/silero_vad.onnx` is used regardless);
   - verifies local VAD loads;
   - pre-downloads KWS and SenseVoice models (non-fatal);
   - lists microphone input devices;
   - creates the **`OceanDive`** desktop shortcut (`windows\OceanDive.vbs`, launches `pythonw` without a bar console, backend console minimized to taskbar logging to `brain.log`, icon `assets\oceandive.ico`).
3. Launch via the **OceanDive** desktop icon or `windows\OceanDive.vbs` (the floating bar itself uses `pythonw` with no black window; the backend runs in a minimized taskbar console that logs to `brain.log`). `windows\start_windows.bat` also works (also keeps a minimized backend console).

From a Git checkout:

```bat
git clone https://github.com/moc033702-svg/OceanDive.git
cd OceanDive
安装 OceanDive.bat
```

### Optional `.env.local` config (instead of the Settings UI)

```bat
copy .env.example .env.local
```

```ini
SKYDIVE_API_BASE_URL="https://api.deepseek.com/v1"
SKYDIVE_MODEL="deepseek-flash"
SKYDIVE_API_TOKEN="sk-your-key"
```

`.env`, `.env.local` and `settings.json` are git-ignored **and** forbidden from release zips by `package_dist.py`. **Never** put a real key in a file tracked by git.

---

## Settings reference

Tabs: **API 与模型 / API & Model**, **通用 / General**, **权限 / Permissions**, **快捷键 / Shortcuts** (UI language switch under General → Language & appearance).

On **API & Model**:

| Group | Label | Notes |
| :--- | :--- | :--- |
| Vision model & realtime API | **Protocol** | `HTTP VLM` is the default and the protocol fully verified for this release. `OpenAI Realtime` and `Gemini Live` are experimental built-in options not exercised end-to-end in this Windows release; stick to `HTTP VLM` for desktop tasks |
| | **API base URL** (`接口地址`) | e.g. `https://api.deepseek.com/v1` |
| | **Model ID** (`模型名称`) | vision-capable model, e.g. `deepseek-flash` |
| | **API key** (`API 密钥`) | masked by default with **显示 / Show** toggle; leave blank to keep the saved key; keyless local servers may leave it empty |
| Speech recognition | **Engine** (`识别引擎`) | On-device local SenseVoice by default (no key); remote OpenAI-compatible ASR optional |
| Device & connection | **Control target** (`控制设备`) | Windows desktop by default (Android ADB target also selectable) |
| Behavior | Virtual AI cursor | show/hide AI pointer indicator |
| Screen capture | **Longest edge** / **JPEG quality** | Screen width/height are **auto-detected**. Longest edge defaults to 1280; 1920–2560 on 4K if needed (slower and more tokens) |

On **General**:

- **Speak replies aloud** (`语音播报回复`): local SAPI voice output; mic pauses briefly during playback to prevent echo self-triggering.
- **Hold-to-talk key**: `Right Ctrl` (default), `Right Alt`, `F8`, `F9` or off.
- **Microphone device** (`麦克风设备`): dropdown of input devices (default = system default) plus **刷新设备 / Refresh**. **Switching takes effect immediately** — the active mic stream closes in milliseconds and reopens on the chosen device without restarting.
- **Test microphone** (`麦克风自检`): records 2.5 s and transcribes locally so you can see exactly what it heard.
- **About & open-source licenses** (`关于与开源许可`): required model/software attributions and a **View open-source notices** viewer (window title *Open-source licenses & credits*).

Settings persist to `%LOCALAPPDATA%\MiniSkydive\settings.json` on your PC (never committed or zipped).

---

## Using it & shortcuts

| Input | Behaviour |
| :--- | :--- |
| **Wake word 「小助手」** | Chime + green **「我在听」** badge; **15 s** command window refreshed on each utterance and task completion; natural 0.3–3 s pause allowed, or say wake word and command together |
| **Hold Right Ctrl (PTT)** | No wake word; works while Live wake listening is paused. Mic opens on press, closes right after an 80 ms closing tail; cuts off spoken replies (barge-in) |
| **Text box** | `Enter` sends, `Esc` stops current task |

**False-trigger protection**: streaming KWS handles instant wake; if tiny KWS misses a soft wake word, local SenseVoice ASR double-checks the segment — **only transcripts starting with the wake word execute**. Mid-sentence mentions (e.g. searching for the word), chatter or TV audio do not start tasks or spend LLM tokens. Leading wake words are stripped; mid-sentence ones are kept.

**Shipped defaults & Mic memory**:

- **Release zip**: `windows/launch.args` contains `--start-paused` and `proactive_screen_watch = false` in the archived `config.toml`. So on very first launch wake-word listening is paused and PTT works right away. Click **Mic** once to enable 「小助手」; **your choice (on or off) is saved and restored on later launches**.
- **Source checkout**: no `launch.args`; `wake.enabled = true` and `proactive_screen_watch = false` — wake-word listening starts live immediately.

| Key | Action |
| :--- | :--- |
| `Enter` | Send text command; **confirm** when a high-risk card is waiting |
| `Right Ctrl` | Hold to talk (reassignable in Settings) |
| `Ctrl + Space` (bar focused) | Pause/resume wake listening (Mic button works globally) |
| `Ctrl + ,` | Open Settings |
| `Esc` | **Cancel** pending confirmation; otherwise **stop task and clear ink** (does not mute wake listening) |
| `Esc × 2` | Pause voice listening |
| **Move mouse / type** | Immediately stops OceanDive and hands control back to you |

---

## Safety gate and takeover

A deterministic risk gate (`src/skydive_agent/actions/risk.py`) runs before actions reach the OS (`safe` / `notice` / `confirm` / `block`).

Default policy `high_risk` (`[agent] confirm_policy` in `config.toml`, `high_risk` or `strict`) asks only for genuinely high-risk operations: deleting/uninstalling/formatting, payments/transfers, typing keys/card numbers, opening shells or running non-read-only commands. Answer with **Enter = confirm, Esc = cancel**, say/type 「确认」/「取消」, or ignore for 20 s (auto-deny). Typing into password fields, non-`http(s)` URLs and blocklisted shell commands are refused outright.

For UIA-detectable click/drag targets, OceanDive snaps to and probes the target before acting and re-verifies it after confirmation before dispatch (probes run off the event loop). **Moving your mouse or pressing keys immediately stops execution**; OS injected-input flags keep its own clicks from being mistaken for yours.

---

## Troubleshooting

1. **Installer says Python missing**: run `winget install Python.Python.3.12` in PowerShell (or install Python 3.12 from python.org) and double-click `安装 OceanDive.bat` again.
2. **`pip install` network errors**: check network/proxy or configure a PyPI mirror, then re-run the installer — it is idempotent.
3. **「小助手」 does not respond**: click **Mic** to enable listening (paused on first zip launch); allow desktop apps in Windows Microphone privacy settings; in **Settings → General → Voice input** select your real microphone in **Microphone device** and run **Test microphone**.
4. **Hold-to-talk silent or inaccurate**: press, wait for the recording indicator, speak, then release; run **Test microphone** to inspect the local transcript.
5. **Cannot click elevated windows (UIPI)** (e.g. Task Manager): click **Restart as admin** on the **Permissions** tab.
6. **Logs**: `Win + R` → `%LOCALAPPDATA%\MiniSkydive\logs` → `brain.log` and `client.log`. Session archives default to `runs/` (git-ignored).
7. **Full quit**: use Quit on the bar; if the brain keeps running in the background (only when not launched with `--owns-backend`), end the `python.exe` process in Task Manager.
8. **Local API**: binds to `127.0.0.1:8790` without a login — keep `[server] host = "127.0.0.1"` (never `0.0.0.0`). It rejects cross-site browser requests and DNS rebinding.

---

## Known limits & measured performance

- **Primary monitor only** — secondary monitors are neither seen nor clicked.
- **Screenshots leave your PC to your chosen LLM endpoint.** Avoid using it over sensitive screens, or point it to a local model server.
- **No hardware AEC**: Live mic pauses during spoken replies (PTT barge-in still works); use headphones or hold-to-talk with loud external speakers.

**Measured latency (CPU, DeepSeek `deepseek-flash`, synthetic-desktop dry-run, 0 confirmation cards)**:

- Local KWS + Silero VAD inference per 40 ms audio block: **~1.3 ms** (worker thread pool, event loop unblocked).
- Hold Right Ctrl release → local ASR + task start: **130–157 ms** (median ~0.14 s).
- Wake command speech end → task start: **31–99 ms**.
- Simple open commands ("open Notepad / Calculator"): **0 LLM calls**, first action **2–3 ms** plus a brief spoken confirmation.
- Vision multi-step tasks: LLM first token median **475–717 ms**, first action median **529–825 ms**, full round median **731 ms** (range **597–1174 ms**); screen verification runs asynchronously in the background.

---

## Development & tests

```bash
pip install -e ".[dev]"
pytest -q
```

Current verified result on this public repository: **`371 passed, 1 skipped`** (the skipped test checks optional legacy prebuilt `MiniSkydive-Windows-x64-Setup.exe` files; upstream's `tests/test_linux_client.py` for the Linux client is omitted along with the `linux/` tree). Tests run fully offline (no real mic, mouse, desktop clicks, Tk windows or live LLM calls). Layout:

```
src/skydive_agent/        Brain: skydive_agent Python package
  actions/                action parsing, platform executors, risk gate, UIA probing
  agent/                  runtime, prompts, slow verifier
  api/                    local HTTP/WebSocket server, session protocol, console page
  audio/                  microphone, Silero VAD, SenseVoice ASR, KWS (kws.py)
  context/                session history and memory
  llm/                    OpenAI-compatible client and Realtime bridge
  models/                 bundled silero_vad.onnx and LICENSE.silero.txt
windows/                  Windows floating-bar client, installer and launchers
licenses/                 verbatim SenseVoiceSmall license and Silero MIT text
docs/                     Windows platform companion docs
scripts/                  package_dist.py (release zip), build_icon.py, image_dedup_proxy.py
plugin/                   optional MCP computer-use plugin for external agents (Claude Code, Codex, etc.)
tests/                    offline pytest suite
```

This public repository focuses on the Windows desktop release. The upstream macOS, Android and Linux client/benchmark trees from MiniSkydive are not part of this release repository.

---

## License, attribution & provenance

### Code license

- **OceanDive** is licensed under **Apache License 2.0** (see [`LICENSE`](LICENSE)).
- Derived from **[MiniSkydive](https://github.com/MiG-NJU/MiniSkydive)** (Apache-2.0). See [`NOTICE`](NOTICE) and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md). `LICENSE` keeps the official unmodified Apache-2.0 text (standard practice leaves the appendix copyright template unfilled); copyright and derived-work notices live in `NOTICE`.
- Security & key-handling notes: [`SECURITY.md`](SECURITY.md).

### SenseVoiceSmall model attribution (required by Agreement §2.2)

- SenseVoiceSmall weights are licensed under the **FunASR Model Open Source License Agreement v1.1** plus its **commercial-use clarification** (not MIT). Commercial use and ONNX/INT8 distribution or separate user download (explicitly including third-party `sherpa-onnx` builds such as [`csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17`](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17)) are permitted and do not require open-sourcing your app, **but you must retain the model name and credit the source and authors (§2.2)**.
- Upstream's recommended credit notice (shown verbatim in `NOTICE`, `THIRD_PARTY_NOTICES.md` and **inside the app** under Settings → General → About & open-source licenses and the Licenses viewer):

  > SenseVoiceSmall by FunAudioLLM / FunASR, Alibaba Group. [Original model](https://huggingface.co/FunAudioLLM/SenseVoiceSmall) · [FunASR Model License v1.1 and SenseVoiceSmall clarification](https://github.com/QwenAudio/SenseVoice/blob/main/MODEL_LICENSE.md)

- Verbatim license text ships at [`licenses/SenseVoiceSmall-MODEL_LICENSE.md`](licenses/SenseVoiceSmall-MODEL_LICENSE.md). Weights are **not** bundled in git or zip — the installer downloads them on your machine.

### Other models and Python libraries

- **Wake-word model `kws-zipformer-zh-en-3M-2025-12-20`** (k2-fsa / icefall): **Apache-2.0**, confirmed publicly by model author `pkufool` at <https://github.com/k2-fsa/sherpa-onnx/issues/3802#issuecomment-6052663364>.
- **Silero VAD (`silero_vad.onnx`)**: **MIT License**, Copyright (c) 2020-present Silero Team — verbatim text in `src/skydive_agent/models/LICENSE.silero.txt` and `licenses/LICENSE.silero.txt`; upstream <https://github.com/snakers4/silero-vad>.
- **Python runtime packages** (installed unmodified from PyPI via pip, never vendored here):
  - `pynput` is **LGPL-3.0** (<https://github.com/moses-palmer/pynput>), used unmodified as an external dependency; corresponding source is available from PyPI/GitHub.
  - Apache-2.0: `sherpa-onnx`, `python-multipart`. MIT: `onnxruntime`, `sounddevice`, `comtypes`, `mss`, `pypinyin`, `pydantic`. MIT-CMU: `pillow`. BSD-3-Clause: `numpy` (with bundled 0BSD/MIT/Zlib/CC0 parts), `starlette`, `uvicorn`, `websockets`, `httpx`.
  - TTS uses built-in Windows SAPI voices (not redistributed).

### Open-source references and provenance

- **sherpa-onnx** (<https://github.com/k2-fsa/sherpa-onnx>, Apache-2.0): local KWS (`threshold=0.25` tuning per official docs <https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html>) and SenseVoice ONNX runtime.
- **pynput**: callbacks returning `False` or raising `StopException` stop listeners per its contract, so OceanDive callbacks always return `None` with a liveness supervisor.
- **Windows SAPI** (`SAPI.SpVoice`): echo guard follows [`ISpeechVoiceStatus::RunningState`](https://learn.microsoft.com/zh-cn/previous-versions/windows/desktop/ms722545(v=vs.85)) (`SRSEDone = 1` idle, `SRSEIsSpeaking = 2` speaking) with startup grace and a 300 ms tail.
- **Home Assistant `assist_pipeline`** (<https://github.com/home-assistant/core/blob/dev/homeassistant/components/assist_pipeline/vad.py>): pre-roll buffering and follow-up window reference; OceanDive plays a pre-rendered WAV chime asynchronously and does **not** mute the mic for a long window afterwards, so commands right after the wake word are never clipped.
- **Microsoft `LowLevelKeyboardProc`** (<https://learn.microsoft.com/en-us/windows/win32/winmsg/lowlevelkeyboardproc>): hooks exceeding `LowLevelHooksTimeout` (1000 ms on Win10 1709+) are silently removed by Windows; callbacks do minimal non-blocking work and supervision creates **fresh** `Listener` instances.

> Naming: user-facing branding is `OceanDive`. For compatibility with existing installs and the wire protocol, internal identifiers — package `skydive_agent`, `%LOCALAPPDATA%\MiniSkydive`, and headers such as `X-SkyDive-Session-Id` — are intentionally unchanged.
