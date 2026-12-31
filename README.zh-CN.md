# OceanDive

**本地语音 + 视觉的 Windows 桌面智能体。** 喊一声「小助手」或按住右 `Ctrl` 说一句话，它看懂你的屏幕，替你移动鼠标、点击、打字，并用电脑自带声音简短回复你。

<p>
  <a href="README.md">English</a> &nbsp;|&nbsp; <strong>简体中文</strong>
</p>

<p>
  <img src="https://img.shields.io/badge/License-Apache%202.0-475569?style=flat-square" alt="Apache-2.0" />
  <img src="https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.13-3776ab?style=flat-square&logo=python&logoColor=white" alt="Python 3.11–3.13" />
  <img src="https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-0078d4?style=flat-square&logo=windows11&logoColor=white" alt="Windows 10/11 x64" />
</p>

仓库主页：<https://github.com/moc033702-svg/OceanDive> · 问题反馈：<https://github.com/moc033702-svg/OceanDive/issues>

---

## 60 秒快速上手（只看这四步就能跑起来）

1. **下载**：到 [Releases](https://github.com/moc033702-svg/OceanDive/releases/latest) 下载 **`OceanDive-win64.zip`** 并解压（得到 `OceanDive` 文件夹）。
2. **安装**：双击文件夹里的 **`安装 OceanDive.bat`**，等它自己跑完（约 3–10 分钟，取决于网速；会装依赖、下载本地语音模型并在桌面生成 **`OceanDive`** 图标）。
   - 脚本会自动寻找 **Python 3.11 / 3.12 / 3.13**（包括 `py` 启动器、PATH 上的 `python`、uv 管理的 Python 和常见安装目录）。如果都没找到，窗口会直接打印一行安装命令（`winget install Python.Python.3.12`），照着装完再双击一次即可。
3. **填 API（只需填 3 个格子）**：双击桌面 **OceanDive** 图标。第一次启动如果没配 Key 会自动弹出设置窗口，在 **「API 与模型」** 页填：
   - **接口地址**：`https://api.deepseek.com/v1`（或任何支持图片输入的 OpenAI 兼容接口地址）；
   - **模型名称**：支持看图（视觉）的模型 ID，例如 `deepseek-flash`（也可填你自己的视觉模型）；
   - **API 密钥**：你自己的 Key（点右边的 **「显示」** 可核对输入；Key 只存在你自己电脑本地）。
   - 点右下角 **「保存并应用」（Save & Apply）**，立即生效，不用重启。
   - **屏幕宽高不用填**：软件会自动读取显示器分辨率并换算点击坐标（只有 4K 屏觉得看不清小图标时才需要调 **「最长边」**）。
4. **开始说话**（二选一）：
   - **最省心**：直接 **按住键盘右边的 `Ctrl`（Right Ctrl）** 说话，比如「打开记事本」，**说完松手**，约 0.15 秒本地识别完就开始干活（此方式不需要唤醒词，任何时候都能用）。
   - **免提唤醒**：点一下悬浮条上的 **Mic** 按钮开启语音监听，喊 **「小助手」**，听到 **「叮」** 声、悬浮条变绿（「我在听」）后直接说指令。开启状态会被记住，下次启动不用再点。

> 更细的小白说明见随包的 [使用说明.md](使用说明.md)。

---

## 这是什么

OceanDive 由两部分组成：

| 组件 | 位置 | 作用 |
| :--- | :--- | :--- |
| 大脑（runtime） | `src/skydive_agent/`（Python 包 `skydive_agent`） | 本地 HTTP/WebSocket 服务（`127.0.0.1:8790`）：截屏、调用视觉大模型、解析动作、下发鼠标键盘指令、执行安全闸 |
| 悬浮条客户端 | `windows/miniskydive_win.py`（Tk + Win32） | 底部悬浮条：状态、文本框、麦克风开关、屏幕标注层、中英文设置窗口 |

- **语音识别**（SenseVoiceSmall int8 ONNX）与**唤醒词**（sherpa-onnx KWS `kws-zipformer-zh-en-3M`）都在**本机 CPU 上离线运行，不需要 GPU**，也不需要语音识别 API Key。
- **视觉决策**走你自己配置的 OpenAI 兼容视觉大模型接口（`config.toml` 默认示例为 DeepSeek `https://api.deepseek.com/v1` + `deepseek-flash`，可换成任何支持图片输入的 OpenAI 格式端点）。
- **语音播报**使用 Windows 系统自带的 SAPI 语音（离线、无需额外 Key，可在设置里关）。

> **隐私提示**：执行需要看屏幕的任务时，当前屏幕截图会发送给你配置的模型接口。请只连接你自己信任的端点。API Key 只保存在本机（`%LOCALAPPDATA%\MiniSkydive\settings.json` 或你自己手动创建的 `.env.local`），本仓库与发行 zip 均不包含任何密钥。

---

## 系统要求

- **Windows 10 / 11，64 位**
- **Python 3.11、3.12 或 3.13**（安装脚本会自动探测并创建独立 `.venv`，不污染系统 Python；也支持用 `uv` 自动准备 3.12。暂不建议 Python 3.14，部分语音依赖尚无预编译轮子）
- **一个麦克风**（Windows「设置 → 隐私和安全性 → 麦克风」中允许桌面应用访问）
- **安装时需要联网**：`pip install` 拉取依赖；安装器会预下载本地语音模型（SenseVoice int8 约 239 MB + KWS 唤醒模型约 15 MB；KWS 优先从 GitHub Release 下载并做 SHA-256 校验、备源为 Hugging Face 镜像，ASR 从 `hf-mirror.com` 下载、失败回退 `huggingface.co`）。预下载失败不影响安装完成，首次使用时还会自动重试。
- `silero_vad.onnx`（VAD 模型，MIT 许可）已随仓库和 zip 附带，无需下载，也不需要安装 2 GB 的 PyTorch。

---

## 详细安装说明

1. 解压 `OceanDive-win64.zip`（zip 内顶层目录为 `OceanDive/`）。
2. 双击根目录 **`安装 OceanDive.bat`**（转调 `windows\install_windows.bat`）。安装器依次：
   - 自动探测可用的 Python 3.11–3.13 并创建/修复 `.venv`（自动跳过 Windows 商店 `python.exe` 占位存根和过新的 Python 3.14；找不到时给出中文安装指引并以退出码 1 停止）；
   - 如无 `pip` 则用 `ensurepip` 引导（兼容 `uv` 创建的虚拟环境）；
   - `pip install -e . mss`；
   - 以 `--no-deps` 尝试安装 `silero-vad`（失败则用随包自带的 `src/skydive_agent/models/silero_vad.onnx`）；
   - 校验本地 VAD 能正常加载；
   - 预下载本地 KWS 与 SenseVoice 模型（非致命）；
   - 列出当前可见的麦克风输入设备（无设备时打印警告）；
   - 创建桌面快捷方式 **`OceanDive`**（指向 `windows\OceanDive.vbs`，无黑框运行，图标为 `assets\oceandive.ico`；悬浮条用 `pythonw` 无黑窗，后端控制台最小化在任务栏并将日志写入 `brain.log`）。
3. 启动：双击桌面 **OceanDive** 图标，或直接双击 `windows\OceanDive.vbs`（悬浮条用 `pythonw` 运行不弹黑窗；后端控制台最小化在任务栏，输出已写入 `brain.log`）。`windows\start_windows.bat` 也可用（同样留一个最小化的后端日志窗口）。

也可以用 **Git 源码** 安装：

```bat
git clone https://github.com/moc033702-svg/OceanDive.git
cd OceanDive
安装 OceanDive.bat
```

### 手动配置文件（可选，替代界面填 Key）

不习惯在设置窗口填 Key 的进阶用户，可以复制 `.env.example` 为 `.env.local` 后编辑：

```bat
copy .env.example .env.local
```

```ini
SKYDIVE_API_BASE_URL="https://api.deepseek.com/v1"
SKYDIVE_MODEL="deepseek-flash"
SKYDIVE_API_TOKEN="sk-你的密钥"
```

`.env`、`.env.local`、`settings.json` 都在 `.gitignore` 里且被 `package_dist.py` 明确禁止打进发行包。**永远不要把真实 Key 写进任何会被 git 提交的文件。**

---

## 设置窗口说明

设置窗口分 **「API 与模型」/「通用」/「权限」/「快捷键」** 四页（在 `通用` 的「语言与外观」里可切换中文 / English 界面）。

「API 与模型」页：

| 分组 | 界面标签 | 说明 |
| :--- | :--- | :--- |
| 视觉模型与实时接口 | **协议 / Protocol** | `HTTP VLM` 是本次发布完整验证并推荐的默认协议；`OpenAI Realtime`、`Gemini Live` 为代码内置的实验性实时接口选项，本次 Windows 版本未做端到端验收，日常桌面操作请选 `HTTP VLM` |
| | **接口地址**（`API base URL`） | OpenAI 兼容的 `/v1` 地址，例如 `https://api.deepseek.com/v1` |
| | **模型名称**（`Model ID`） | 支持图片输入的模型 ID，例如 `deepseek-flash` |
| | **API 密钥**（`API key`） | 默认圆点遮罩，右侧「显示 / Show」可切换明文；留空表示保留已保存的 Key；本机免密钥服务（如本地 Ollama/vLLM）可留空 |
| 语音识别 | **识别引擎**（`Engine`） | 默认「本机离线」（零 Key、本地 SenseVoice），也可切到远程 OpenAI 兼容 ASR 接口 |
| 设备与连接 | **控制设备**（`Control target`） | `Windows 桌面`（默认）；也可选安卓 ADB 目标 |
| 交互 | **虚拟 AI 光标** | 是否显示 AI 鼠标位置指示 |
| 屏幕捕获 | **最长边** / **JPEG 质量** | 屏幕宽高**自动识别**，无需手填；最长边默认 1280，4K 屏看不清小字时可调到 1920–2560（越大越清晰但更慢、更费 token） |

「通用」页的语音相关设置：

- **语音播报回复**：开启后助手回复用本机 SAPI 声音读出（播报时麦克风自动防回声），关闭则只弹文字气泡。
- **按住说话按键**：可选 `Right Ctrl`（默认）/ `Right Alt` / `F8` / `F9` / 关闭。
- **麦克风设备**：下拉选择具体输入设备（默认「系统默认麦克风」），点 **「刷新设备」** 重新扫描。**切换后立刻生效，无需重启**——正在打开的麦克风流会在毫秒级关闭并用新设备重开。
- **麦克风自检**：录 2.5 秒并在本机离线识别，直接告诉你听到了什么或是否无声。
- **关于与开源许可**：显示本项目与第三方模型/组件许可署名，点 **「查看开源协议与第三方署名」** 查看完整声明全文。

所有设置保存后写入本机 `%LOCALAPPDATA%\MiniSkydive\settings.json`，不会进入任何 git 仓库或压缩包。

---

## 使用方式与快捷键

| 方式 | 说明 |
| :--- | :--- |
| **唤醒词「小助手」**（离线 KWS + 本地 ASR 复核） | 喊「小助手」后听到 **「叮」** 提示音并变绿 **「我在听」**，**15 秒**内直接说指令即可（每次开口和任务完成都会自动续 15 秒窗口），唤醒词与指令之间停顿 0.3～3 秒没问题；也可连着说「小助手打开记事本」 |
| **按住 Right Ctrl 说话**（PTT） | **无需唤醒词**，免提暂停时也能用。按下才开麦、松手收完 80ms 尾音后立即关麦；自动打断正在播报的语音回复（barge-in） |
| **悬浮条文本框** | 输入文字按 `Enter` 发送，`Esc` 停止当前任务 |

**防误触发设计**：流式 KWS 负责低延迟唤醒与提示音；若 KWS 漏听轻声唤醒词，会把短句交给本地 SenseVoice 复核一次，**只有识别文本以唤醒词开头才执行**。句中提到「小助手」（如「帮我查一下小助手这个词」）、旁人聊天或电视声都不会触发任务、不消耗模型额度。句首唤醒词会自动剥离，句中保留。

**默认状态与记忆**：

- **发行 zip**：`windows/launch.args` 为 `--start-paused`，且 zip 内 `config.toml` 的 `proactive_screen_watch = false`（不会盯着屏幕主动乱动）。因此 zip **首次启动**时免提「小助手」暂停、按住 Right Ctrl 立即可用；点一次 **Mic** 开启免提后，**开启/关闭选择会被记住**，下次启动按你的选择恢复。
- **从源码目录直接运行**：无 `launch.args`，默认 `wake.enabled = true` 且 `proactive_screen_watch = false`，「小助手」监听直接开启。

| 按键 | 作用 |
| :--- | :--- |
| `Enter` | 发送文本框指令；有待确认的高风险动作时 **= 确认** |
| `Right Ctrl` | 按住说话（可在设置里改为 Right Alt / F8 / F9 或关闭） |
| `Ctrl + Space`（悬浮条聚焦时） | 暂停 / 恢复免提语音监听（点悬浮条 Mic 按钮不受焦点限制） |
| `Ctrl + ,` | 打开设置窗口 |
| `Esc` | 有待确认卡片时 **取消**；否则 **停止当前任务并清除屏幕标注**（不会关闭语音监听） |
| `Esc × 2` | 暂停语音监听 |
| **动鼠标 / 打字** | 在它操作时你一旦操作鼠标键盘，它**立即停手让出控制权** |

---

## 安全闸与随时接管

动作下发系统前会经过确定性风险闸（`src/skydive_agent/actions/risk.py`），静态规则匹配，模型无法用话术绕过。四档：`safe`（直接执行）/ `notice`（标注不打扰）/ `confirm`（先问用户）/ `block`（直接拒绝）。

默认策略 `high_risk`（`config.toml` 的 `[agent] confirm_policy` 可切 `high_risk` / `strict`）只在真正高风险时弹确认卡片：

- 删除/卸载/格式化/清空/注销/恢复出厂；购买/支付/转账/下单
- 输入疑似 API Key 或卡号；打开 `cmd`/`powershell`/`regedit` 等 shell 或执行非只读命令
- 确认方式：按 **Enter 确认 / Esc 取消**，或直接说/输入「确认」「取消」；20 秒无回答视为拒绝
- 直接拦截（`block`）的情况：往密码框输入、打开非 `http(s)` 链接、命中黑名单的 shell 命令

**防误删与目标核对**：对 UIA 可探测的点击/拖拽目标，执行前会先吸附并探测控件信息，确认执行后再次核对目标未变才下发（探测在线程池执行，不卡界面事件循环）；`close` 类操作在 `high_risk` 下不弹确认但受接管保护。**任何时候你动鼠标或键盘都会立即打断它**，Windows 注入标记保证它自己的点击不会误判成你的操作。

---

## 故障排查 30 秒自查

1. **双击安装脚本提示没有 Python**：按窗口里打印的方法安装 Python 3.12（例如 PowerShell 运行 `winget install Python.Python.3.12`），装完重新双击安装脚本。Windows 商店弹出来的 `python.exe` 不是真 Python，脚本已经会自动跳过它。
2. **`pip install` 失败（红字网络超时）**：检查网络/代理，或给 pip 配国内镜像后重新双击 `安装 OceanDive.bat`（脚本可反复运行，幂等）。
3. **喊「小助手」没反应**：
   - 看悬浮条 **Mic** 是否开启（zip 首次默认暂停免提监听，点一下 Mic 开启）；
   - 确认 Windows「设置 → 隐私和安全性 → 麦克风」允许桌面应用访问；
   - 去 **设置 → 通用 → 语音输入**：下拉 **「麦克风设备」** 选对正在用的麦克风（笔记本内置麦 / 耳机麦），再点 **「麦克风自检」** 看能不能识别出你说话。
4. **按住说话没反应 / 识别不准**：按住 Right Ctrl 看到状态提示后再开口、说完再松手；用「麦克风自检」看本地识别原文；正常语速离麦 20–50cm 即可。
5. **点不动管理员软件（如任务管理器，UIPI 限制）**：到设置 **「权限」** 页点 **「以管理员身份重启」**。
6. **日志在哪**：按 `Win + R` 输入 `%LOCALAPPDATA%\MiniSkydive\logs` 回车：`brain.log`（大脑/ASR/唤醒）和 `client.log`（悬浮条/麦克风）。会话历史与截图帧默认归档在 `runs/`（已 gitignore）。
7. **彻底退出**：点悬浮条菜单的 **「退出程序」**；后台大脑若仍在运行，可在任务管理器结束对应 `python.exe`（仅当没有用 `--owns-backend` 启动时）。
8. **本地端口安全**：大脑只监听 `127.0.0.1:8790`（无登录校验），请保持 `config.toml` 里 `[server] host = "127.0.0.1"`，不要改成 `0.0.0.0` 暴露到局域网；它会拒绝外部网页跨站请求和 DNS 重绑定。

---

## 已知限制与实测性能

- **只看、只点主显示器**：多屏环境下副屏既看不到也点不到。
- **整屏截图发给模型接口**：屏幕上出现的聊天、文档等都会包含在截图里，请在使用敏感信息界面时暂停或改用本地模型服务。
- **外放回声无硬件级 AEC**：语音播报期间免提 Live 麦克风短暂挂起防自触发（按住 Right Ctrl 说话不受影响）；扬声器外放特别响时建议用耳机或按住说话。
- **模型下载**：首次安装需联网下载约 254 MB 本地模型（SenseVoice int8 实测约 239 MB + KWS 模型）；`silero_vad.onnx` 已随包附带。

**本机实测延迟（Windows CPU，DeepSeek `deepseek-flash`，合成桌面图 dry-run，0 次确认弹窗）**：

- 本地 KWS + Silero VAD 每 40ms 音频块推理约 **1.3 ms**（独立线程池，不阻塞网络事件循环）。
- 按住 Right Ctrl 松手 → 本地 ASR 识别并启动任务 **130–157 ms**（多次实测中位约 0.14 s）。
- 唤醒后指令语音结束 → 启动任务 **31–99 ms**。
- 「打开记事本 / 计算器」等简单打开指令走 **0 次模型调用**即时通道：首动作 **2–3 ms**，并用中文简短播报「已打开…」。
- 需要看屏幕的多步任务：LLM 首 token 中位 **475–717 ms**、首个动作中位 **529–825 ms**、整轮完成中位 **731 ms**（范围 **597–1174 ms**）；画面复核在后台异步完成，不占用首动作时间。

---

## 开发与测试

```bash
pip install -e ".[dev]"
pytest -q
```

本公开仓库当前实测 **`371 passed, 1 skipped`**（跳过的 1 项是旧版预编译 `MiniSkydive-Windows-x64-Setup.exe` 存在性检查；上游专门测试 Linux 客户端的 `tests/test_linux_client.py` 随 `linux/` 目录一并不在本 Windows 发行仓中）。测试全部离线运行，不打开真实麦克风、不移动真实鼠标、不弹真实窗口、不调用真实模型 API。目录结构：

```
src/skydive_agent/        大脑：Python 包 skydive_agent
  actions/                动作解析、平台执行器、安全闸 (risk.py)、UIA 探测
  agent/                  运行时 (runtime.py)、提示词、慢思考校验
  api/                    本地 HTTP/WebSocket 服务、会话协议、console 页面
  audio/                  麦克风、Silero VAD、SenseVoice ASR、KWS 唤醒 (kws.py)
  context/                会话历史与记忆
  llm/                    OpenAI 兼容客户端与 Realtime 桥接
  models/                 随附 silero_vad.onnx 及 LICENSE.silero.txt
windows/                  Windows 悬浮条客户端、安装器与无黑框启动脚本
  miniskydive_win.py      Tk + Win32 客户端
  ui_components.py        富界面组件（含设备选择、密钥显隐、许可署名页）
  ui_i18n.py              中英文文案（en / zh-CN 键严格对齐）
  voice_output.py         SAPI 语音播报与防回声状态机
  OceanDive.vbs           无黑框启动器
  install_windows.bat     安装器（自动选择 Python 3.11–3.13）
licenses/                 SenseVoiceSmall 模型协议原文、Silero MIT 许可文本
docs/                     Windows 平台补充文档
scripts/                  package_dist.py（构建发行 zip）、build_icon.py、image_dedup_proxy.py
plugin/                   可选 MCP 电脑控制插件（供 Claude Code / Codex 等外部 Agent 调用）
tests/                    pytest 离线测试套件
```

本公开仓库聚焦 Windows 桌面版。派生上游 MiniSkydive 中的 macOS / Android / Linux 客户端与基准评测目录不在本发行仓库中。

---

## 许可、署名与来源（License & Notices）

### 代码许可

- **OceanDive** 代码以 **Apache License 2.0** 开源，原文见 [`LICENSE`](LICENSE)。
- 本项目派生自开源项目 **[MiniSkydive](https://github.com/MiG-NJU/MiniSkydive)**（Apache-2.0）。上游署名与版权声明见 [`NOTICE`](NOTICE)，完整第三方组件清单见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。
- `LICENSE` 保留 Apache-2.0 官方标准原文（其附录模板中的版权占位行按 Apache 官方惯例不在许可证正文中填写）；本项目的具体版权人与派生声明写在标准位置 `NOTICE` 中。

### 语音识别模型 SenseVoiceSmall（协议第 2.2 条要求的署名）

- SenseVoiceSmall 模型权重适用 **FunASR Model Open Source License Agreement v1.1** 及其 **商用与开源说明（clarification）**（不是 MIT）。许可允许商业使用、允许以 ONNX/INT8 等形式分发或让用户单独下载权重（明确覆盖第三方 `sherpa-onnx` 构建，包括本机下载的 [`csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17`](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17)），不要求你的应用代码开源，但**必须保留模型名称并注明出处与作者（协议第 2.2 条）**。
- 上游官方推荐署名原文（同时展示在软件内 **设置 → 通用 → 关于与开源许可** 及协议查看窗口、`NOTICE`、[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) 中）：

  > SenseVoiceSmall by FunAudioLLM / FunASR, Alibaba Group. [Original model](https://huggingface.co/FunAudioLLM/SenseVoiceSmall) · [FunASR Model License v1.1 and SenseVoiceSmall clarification](https://github.com/QwenAudio/SenseVoice/blob/main/MODEL_LICENSE.md)

- 协议全文逐字副本随仓库与 zip 附带：[`licenses/SenseVoiceSmall-MODEL_LICENSE.md`](licenses/SenseVoiceSmall-MODEL_LICENSE.md)。权重本身不在 git/zip 中打包，由安装脚本在你电脑上单独下载。

### 其他模型与第三方库

- **唤醒词模型 `kws-zipformer-zh-en-3M-2025-12-20`（k2-fsa / icefall）**：**Apache-2.0**。模型作者 `pkufool` 已公开确认 Apache-2.0：<https://github.com/k2-fsa/sherpa-onnx/issues/3802#issuecomment-6052663364>。
- **Silero VAD（`src/skydive_agent/models/silero_vad.onnx`）**：**MIT License**，Copyright (c) 2020-present Silero Team，原文见同目录 `LICENSE.silero.txt` 与 `licenses/LICENSE.silero.txt`，上游 <https://github.com/snakers4/silero-vad>。
- **运行时 Python 依赖**（通过 pip 从 PyPI 原样安装、未修改源码、不在本仓库内嵌）：
  - `pynput` 为 **LGPL-3.0**（<https://github.com/moses-palmer/pynput>），仅作为外部依赖调用；对应源码可从 PyPI / GitHub 获取。
  - `sherpa-onnx`、`python-multipart` 为 Apache-2.0；`onnxruntime`、`sounddevice`、`comtypes`、`mss`、`pypinyin`、`pydantic` 为 MIT；`pillow` 为 MIT-CMU；`numpy` 为 BSD-3-Clause（含附带的 0BSD/MIT/Zlib/CC0 组件）；`starlette`、`uvicorn`、`websockets`、`httpx` 为 BSD-3-Clause。
  - 语音播报使用 Windows 系统内置 SAPI，不分发微软语音二进制。

### 参考的开源经验与文档出处

- **sherpa-onnx**（<https://github.com/k2-fsa/sherpa-onnx>，Apache-2.0）：本地 KWS（`threshold=0.25` 等调参见其官方 KWS 文档 <https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html>）与 SenseVoice ONNX 推理运行时。
- **pynput**：官方契约说明回调返回 `False` 或抛 `StopException` 会终止监听器，因此 OceanDive 所有钩子回调返回 `None` 并配存活监督。
- **Windows SAPI**（系统 `SAPI.SpVoice`）：防回声状态机遵循官方 [`ISpeechVoiceStatus::RunningState`](https://learn.microsoft.com/zh-cn/previous-versions/windows/desktop/ms722545(v=vs.85))（`SRSEDone = 1` 空闲、`SRSEIsSpeaking = 2` 朗读中），配合启动宽限与 300ms 尾音防回声自唤醒。
- **Home Assistant `assist_pipeline`**（<https://github.com/home-assistant/core/blob/dev/homeassistant/components/assist_pipeline/vad.py>）：预滚缓冲与连续对话窗口设计参考；采用预录 WAV 提示音（`winsound` 异步播放）且提示音后不长时间静音麦克风，避免吞掉紧跟唤醒词的指令。
- **Microsoft `LowLevelKeyboardProc` 文档**（<https://learn.microsoft.com/en-us/windows/win32/winmsg/lowlevelkeyboardproc>）：Windows 会静默摘除超过 `LowLevelHooksTimeout`（Win10 1709+ 为 1000ms）的低层钩子，因此回调保持极简并返回 `None`，监督重启时创建**新的** `Listener` 实例。

> 命名说明：用户可见名称统一为 `OceanDive`；为保持已有安装配置与协议兼容，内部 Python 包名 `skydive_agent`、本地配置与模型目录 `%LOCALAPPDATA%\MiniSkydive`、协议请求头（如 `X-SkyDive-Session-Id`）保持原样。
