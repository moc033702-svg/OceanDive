# Third-Party Notices and Licenses

OceanDive is licensed under the **Apache License, Version 2.0** (see `LICENSE`).
OceanDive derives from **MiniSkydive** (<https://github.com/MiG-NJU/MiniSkydive>, Apache-2.0); see `NOTICE`.

This file lists the third-party projects, model weights and runtime libraries used by OceanDive.
Full license texts that must accompany distributed files are shipped in `LICENSE`, `NOTICE`, `licenses/`,
and `src/skydive_agent/models/LICENSE.silero.txt`. Nothing in this document replaces the original license texts.

---

## 1. Model weights

### 1.1 SenseVoiceSmall — local speech recognition (ASR)

- **Model:** SenseVoiceSmall (int8 ONNX build, downloaded automatically at install time — weights are **not** bundled in this git repository or the release zip).
- **Downloaded ONNX build:** [`csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17`](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17) (fetched via `hf-mirror.com` mirror first, falling back to `huggingface.co`; `model.int8.onnx` ≈ 239 MB + `tokens.txt`).
- **Upstream original model:** <https://huggingface.co/FunAudioLLM/SenseVoiceSmall> · <https://modelscope.cn/models/iic/SenseVoiceSmall>
- **License:** FunASR Model Open Source License Agreement v1.1 **plus** the SenseVoiceSmall commercial-use clarification.
  - Verbatim upstream license text is included at **`licenses/SenseVoiceSmall-MODEL_LICENSE.md`**.
  - Canonical URL: <https://github.com/QwenAudio/SenseVoice/blob/main/MODEL_LICENSE.md>
- **Commercial use & redistribution:** Permitted by the clarification. Running the model in free or paid apps is allowed; converting/quantizing to ONNX/INT8 and letting users download weights (including third-party `sherpa-onnx` builds) is explicitly covered. You do **not** have to open-source your own application under this model agreement.
- **Mandatory attribution (Agreement §2.2, verbatim upstream credit notice):**

  > SenseVoiceSmall by FunAudioLLM / FunASR, Alibaba Group. [Original model](https://huggingface.co/FunAudioLLM/SenseVoiceSmall) · [FunASR Model License v1.1 and SenseVoiceSmall clarification](https://github.com/QwenAudio/SenseVoice/blob/main/MODEL_LICENSE.md)

- **Where this credit appears:** `NOTICE`, this file, `README.md` / `README.zh-CN.md`, and **inside the running app** in *Settings → General (通用) → About & open-source licenses (关于与开源许可)* and the *View open-source notices / 查看开源协议与第三方署名*（按钮）及对应窗口 *Open-source licenses & credits / 开源协议与第三方许可* dialog.

### 1.2 sherpa-onnx KWS `kws-zipformer-zh-en-3M-2025-12-20` — wake-word detection

- **Model:** `sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20` (downloaded at install time with SHA-256 verification; weights are **not** bundled in git).
- **Primary download:** <https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20.tar.bz2> (fallback mirror repo: <https://huggingface.co/mwalikokelvo/sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20>).
- **License:** **Apache-2.0**. Model author (`pkufool`) confirmed Apache-2.0 in the sherpa-onnx repository and updated the ModelScope license accordingly:
  <https://github.com/k2-fsa/sherpa-onnx/issues/3802#issuecomment-6052663364>
- **Documentation:** <https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html>

### 1.3 Silero VAD — voice activity detection (`src/skydive_agent/models/silero_vad.onnx`)

- **License:** **MIT License**, Copyright (c) 2020-present Silero Team.
- **Upstream:** <https://github.com/snakers4/silero-vad>
- **Bundled license text:** `src/skydive_agent/models/LICENSE.silero.txt` (also copied to `licenses/LICENSE.silero.txt`). Verbatim text follows:

```text
MIT License

Copyright (c) 2020-present Silero Team

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## 2. Python libraries (installed via pip from PyPI, unmodified)

OceanDive installs these packages from PyPI into its local `.venv`; their source code is **not** copied into this repository.

| Package | License | Upstream |
| --- | --- | --- |
| `sherpa-onnx` | Apache-2.0 | <https://github.com/k2-fsa/sherpa-onnx> |
| `pynput` | **LGPL-3.0** (used unmodified as an external pip dependency) | <https://github.com/moses-palmer/pynput> |
| `python-multipart` | Apache-2.0 | <https://github.com/Kludex/python-multipart> |
| `onnxruntime` | MIT | <https://github.com/microsoft/onnxruntime> |
| `sounddevice` | MIT | <https://python-sounddevice.readthedocs.io/> / <https://github.com/spatialaudio/python-sounddevice> |
| `comtypes` | MIT | <https://github.com/enthought/comtypes> |
| `mss` | MIT | <https://github.com/BoboTiG/python-mss> |
| `pypinyin` | MIT | <https://github.com/mozillazg/python-pinyin> |
| `pydantic` | MIT | <https://github.com/pydantic/pydantic> |
| `pillow` | MIT-CMU | <https://github.com/python-pillow/Pillow> |
| `numpy` | BSD-3-Clause (with bundled subcomponents under 0BSD, MIT, Zlib, CC0-1.0) | <https://github.com/numpy/numpy> |
| `starlette` | BSD-3-Clause | <https://github.com/encode/starlette> |
| `uvicorn` | BSD-3-Clause | <https://github.com/encode/uvicorn> |
| `websockets` | BSD-3-Clause | <https://github.com/python-websockets/websockets> |
| `httpx` | BSD-3-Clause | <https://github.com/encode/httpx> |

Notes on copyleft / license obligations:

- **`pynput` (LGPL-3.0):** OceanDive imports `pynput` unmodified from an external Python virtual environment. No `pynput` source or object code is merged into OceanDive's source tree or release zip. Its complete corresponding source is available from its upstream repository and PyPI (`pip download --no-binary :all: pynput`). Users may replace the `pynput` package in `.venv` with a modified version.
- **Speech output (TTS):** Uses the Windows operating system's built-in SAPI (`SpVoice` via `comtypes`). No Microsoft voices or binaries are redistributed by OceanDive.
- **`pyobjc-*` (macOS-only optional dependencies in `pyproject.toml`):** MIT license; never installed on Windows (`sys_platform == 'darwin'` marker).

---

## 3. Third-party API services and user data

- **Vision LLM API:** OceanDive sends screenshots and task prompts only to the OpenAI-compatible endpoint **you** configure (for example DeepSeek, DashScope, OpenAI, or a local server such as Ollama/vLLM). Your use of that service is governed by that provider's terms and privacy policy.
- **API keys:** Your API key is stored **only on your own computer** (`%LOCALAPPDATA%\MiniSkydive\settings.json` or local `.env.local`, both excluded from git and release archives). Keys are never included in this repository, release archives, logs shipped by OceanDive, or telemetry (OceanDive contains no telemetry). Never commit a real API key to git.
- **Speech recognition:** By default speech is transcribed **locally on-device** by SenseVoiceSmall; audio is not sent to any cloud ASR service unless you explicitly switch `asr.mode` away from `local`.
