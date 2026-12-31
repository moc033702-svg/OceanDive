# OceanDive Windows 10/11 (x64) 平台补充指南

> 本文是 [README.zh-CN.md](../README.zh-CN.md) 的 Windows 平台补充。项目仓库：<https://github.com/moc033702-svg/OceanDive>，发行包下载：<https://github.com/moc033702-svg/OceanDive/releases/latest>。

OceanDive 在 Windows 10 / 11（x64）上由两部分组成：本地 Python 大脑（`src/skydive_agent`，监听 `127.0.0.1:8790`）与 Tk + Win32 悬浮条客户端（`windows/miniskydive_win.py`）。语音识别（SenseVoiceSmall int8）与唤醒词（sherpa-onnx KWS）在本机 CPU 离线运行，不需要 GPU，也不需要语音 API Key。

## 安装

1. 解压发行包 `OceanDive-win64.zip`（顶层目录 `OceanDive/`）。
2. 双击根目录 **`安装 OceanDive.bat`**（转调 `windows\install_windows.bat`）：
   - 通过真实 `--version` 输出自动探测 Python 3.11 / 3.12 / 3.13（跳过 Windows 商店占位存根和 3.14），找不到时可走 `uv` 自动建 3.12 环境，再不行给出 `winget install Python.Python.3.12` 指引并退出；
   - 创建或修复 `.venv`（缺 `pip` 时用 `ensurepip` 引导）；
   - `pip install -e . mss`；
   - 以 `--no-deps` 尝试安装 `silero-vad`（失败时直接用随包自带的 `src/skydive_agent/models/silero_vad.onnx`，许可 MIT）；
   - 校验本地 VAD 可加载；
   - 预下载本地 KWS 与 SenseVoice 模型（非致命，首次使用会重试）；
   - 列出麦克风输入设备；
   - 创建桌面快捷方式 `OceanDive.lnk`。
3. 启动：双击桌面 **OceanDive** 图标，或 `windows\OceanDive.vbs`（悬浮条 `pythonw` 无黑窗，后端控制台最小化在任务栏）；`windows\start_windows.bat` 也可以（保留最小化后端日志窗口）。

## 首次使用与麦克风

- 首次无 API Key 启动会自动打开设置（仅对非本机接口地址弹一次；本机 `127.0.0.1`/`localhost` 免密钥服务不会误弹）。填 **接口地址 / 模型名称 / API 密钥** 三项后点 **「保存并应用」（Save & Apply）**。
- 屏幕宽高自动识别，只有「最长边」可选调。
- 发行 zip 首次启动免提监听暂停（`windows\launch.args` 为 `--start-paused`），**按住 Right Ctrl 说话随时可用**；点一次 **Mic** 开启「小助手」后，选择会被记住。
- 换麦克风：设置 → **通用 → 语音输入 → 麦克风设备** 下拉选择（点 **刷新设备** 重新扫描），**立即热切换生效**。

## 从源码运行

```bat
git clone https://github.com/moc033702-svg/OceanDive.git
cd OceanDive
windows\install_windows.bat
windows\start_windows.bat
```

常用参数（`windows\miniskydive_win.py --help`）：

| 参数 | 作用 |
| :--- | :--- |
| `--url` | 会话 WebSocket 地址（默认连本机大脑） |
| `--start-paused` | 启动时免提麦克风暂停（未手动改过开关前） |
| `--owns-backend` | 退出客户端时一并请求关闭由它拉起的后端 |

## 打包发行版

```bash
python scripts/package_dist.py --output-dir dist
```

产物为 `dist/OceanDive-win64.zip`，顶层前缀 `OceanDive/`。脚本在内存里把 `config.toml` 的 `proactive_screen_watch` 改成 `false`（不改仓库原文件），生成 `launch.args`，并断言 `.env`、`.env.local`、`settings.json`、`runs/`、`.venv`、缓存等绝不进入压缩包；`NOTICE`、`THIRD_PARTY_NOTICES.md` 与 `licenses/` 必带。

## Windows 特有注意点

- **只操作主显示器**，副屏看不到也点不到。
- **高权限窗口**（UIPI）：在设置的 **「权限」** 页点 **「以管理员身份重启」**。
- **麦克风权限**：Windows 设置 → 隐私和安全性 → 麦克风，允许桌面应用访问。
- **本地接口没有登录校验**：请保持 `config.toml` 里 `[server] host = "127.0.0.1"`。
- **许可与署名**：见根目录 `LICENSE`、`NOTICE`、`THIRD_PARTY_NOTICES.md` 与 `licenses/`，以及设置内「关于与开源许可」。
