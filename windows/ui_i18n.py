"""Centralized English / Simplified Chinese localization for the OceanDive Windows client."""
from __future__ import annotations

import ctypes
import locale
import sys
from typing import Any

SUPPORTED_UI_LANGUAGES = ("auto", "en", "zh-CN")

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        # Status badges
        "st_listening": "LISTENING",
        "st_live": "LIVE",
        "st_armed": "READY",
        "st_hearing": "HEARING",
        "st_thinking": "THINKING",
        "st_planning": "PLANNING",
        "st_working": "ACTION",
        "st_action": "ACTION",
        "st_search": "SEARCH",
        "st_tool": "TOOL",
        "st_paused": "PAUSED",
        "st_idle": "IDLE",
        "st_connecting": "SYNC",
        "st_reconnecting": "RETRY",
        "st_offline": "OFFLINE",
        "st_ptt": "RECORDING",
        "st_armed": "READY",
        # Floating bar
        "bar_placeholder": "Hold Right Ctrl or say 小助手…",
        "bar_placeholder_busy": "Ask OceanDive…",
        "bar_placeholder_paused": "Paused: click Mic for 小助手, or hold Right Ctrl",
        "btn_stop": "Stop",
        "tip_ink": "Screen ink & captions",
        "tip_api": "API URL, Model & Key",
        "tip_activity": "Recent runs & quit",
        "tip_settings": "Settings",
        # Cards & drawers
        "card_reply_kicker": "OceanDive",
        "card_voice_kicker": "LIVE VOICE",
        "btn_restart_admin": "Restart as admin",
        "drawer_api_title": "API & Model",
        "lbl_llm_url": "API base URL",
        "lbl_model": "Model ID",
        "lbl_llm_key": "API key",
        "lbl_key_placeholder": "Enter API key",
        "lbl_asr_short": "Speech recognition",
        "asr_local": "On device",
        "asr_remote": "Remote API",
        "btn_all_settings": "All Settings…",
        "btn_save_apply": "Save & Apply",
        "drawer_act_title": "Recent runs",
        "drawer_act_active": "Active task",
        "btn_full_history": "Full History",
        "btn_quit": "Quit",
        "act_empty": "Speak or type a request to start your first task.",
        "shortcut_foot": "Enter   Send       Ctrl + Space   Voice       Esc   Stop       Esc × 2   Pause",
        "lbl_virtual_cursor": "Virtual AI cursor",
        "lbl_bottom_caption": "Reply captions",
        "btn_clear_ink": "Clear ink",
        # Settings window
        "settings_title": "OceanDive Settings",
        "tab_api": "API & Model",
        "tab_general": "General",
        "tab_permissions": "Permissions",
        "tab_shortcuts": "Shortcuts",
        "runtime_connected": "Connected",
        "runtime_offline": "Offline",
        "api_title": "API & Model",
        "grp_llm": "Vision model & realtime API",
        "lbl_protocol": "Protocol",
        "ph_key_keep": "Saved. Leave blank to keep.",
        "btn_clear": "Clear",
        "grp_asr": "Speech recognition",
        "lbl_asr_engine": "Engine",
        "desc_asr_local": "Speech is recognized locally. No API key needed.",
        "lbl_asr_key": "ASR key",
        "saved_synced": "Changes applied",
        "saved_local_offline": "Saved locally. Reconnect to sync.",
        "saved_bad_capture": "Use 640–3840 px and 30–95% quality.",
        "uac_failed": "UAC elevation was cancelled or unavailable.",
        "btn_close": "Close",
        "grp_lang_theme": "Language & appearance",
        "lbl_ui_lang": "Interface language",
        "opt_auto": "System",
        "lbl_theme": "Appearance",
        "opt_dark": "Dark",
        "opt_light": "Light",
        "opt_glass": "Clear Glass",
        "grp_target": "Device & connection",
        "lbl_target": "Control target",
        "opt_windows": "Windows",
        "opt_android": "Android (ADB)",
        "btn_web_mirror": "Open Web Mirror",
        "grp_capture": "Screen capture",
        "lbl_cap_edge": "Longest edge",
        "lbl_cap_quality": "JPEG quality",
        "grp_behavior": "Behavior",
        "sw_cursor": "Show the virtual AI cursor",
        "sw_caption": "Show short replies and voice transcripts as captions",
        "perm_mic": "Microphone",
        "perm_mic_desc": "Manage microphone access for desktop apps in Windows.",
        "perm_screen": "Overlay capture protection",
        "perm_screen_desc": "Keeps ink and the AI cursor out of screen captures.",
        "st_enabled": "Enabled",
        "perm_uipi": "Administrator access",
        "perm_uipi_std": "Restart as administrator to interact with elevated windows.",
        "perm_uipi_elev": "OceanDive is running as administrator.",
        "st_elevated": "Elevated",
        "btn_open_privacy": "Open settings",
        "btn_refresh": "Refresh Status",
        "hk_voice": "Pause or resume voice input",
        "hk_send": "Send request",
        "hk_esc": "Stop the task and clear ink",
        "hk_esc2": "Pause voice and screen capture",
        # History window
        "hist_title": "OceanDive Task History",
        "hist_count": "Session Runs ({n})",
        "btn_clear_done": "Clear Finished",
        "hist_empty_title": "No Session History Yet",
        "hist_empty_desc": "Speak or type a request to see its progress here.",
        "btn_rerun": "Run Again",
        "badge_active": "ACTIVE",
        "badge_done": "DONE",
        "badge_stopped": "STOPPED",
        "note_interrupted": "Interrupted: the connection to the brain was lost.",
        "card_warning": "Notice",
        "lbl_ws": "WebSocket URL",
        "lbl_asr_endpoint": "ASR endpoint",
        "lbl_asr_model": "ASR model",
        "ph_model": "Enter a model ID",
        "applying": "Applying…",
        "perm_group": "Windows privacy & access",
        "st_unknown": "Unverified",
        "hk_group_bar": "With the floating bar focused",
        "hk_group_global": "During a connected session",
        "hk_ptt": "Hold to talk (works while another window is focused)",
        "hk_confirm": "Confirm or cancel a high-risk action",
        # Push-to-talk & voice self-test
        "grp_voice": "Voice input",
        "lbl_ptt_key": "Hold-to-talk key",
        "opt_ptt_off": "Off",
        "btn_voice_test": "Test microphone",
        "voice_test_hint": "Records 2.5 s and transcribes it on this machine.",
        "voice_test_running": "Recording… speak now.",
        "voice_test_offline": "Voice self-test failed: {detail}",
        "voice_test_no_model": "The speech model is not downloaded yet. Run the installer again or check the model folder.",
        "voice_test_mic_fail": "Could not open the microphone: {detail}",
        "voice_test_ok": "Heard: “{text}” ({db} dBFS)",
        "voice_test_silent": "Nothing was recognized ({db} dBFS). Check the input device and the Windows microphone permission.",
        "msg_ptt_too_short": "That press was too short — hold the key while you speak.",
        "msg_ptt_cancelled": "Push-to-talk cancelled.",
        "msg_ptt_no_signal": "No microphone signal while the key was held. Check the input device and Windows privacy settings.",
        "msg_wake_heard": "Wake word “{keyword}”",
        # High-risk confirmation
        "confirm_title": "Confirm this action?",
        "btn_confirm_enter": "Enter  Confirm",
        "btn_confirm_esc": "Esc  Cancel",
        "confirm_hint": "Enter confirms, Esc cancels. You can also say “yes” or “no”.",
        "msg_confirm_offline": "Verdict not sent: backend disconnected. The confirmation is still waiting — retry after reconnecting.",
        "msg_confirm_timeout": "The confirmation timed out and was treated as declined.",
        # Runtime notices
        "msg_not_sent": "Request not sent. Try again after reconnecting.",
        "msg_mic_unavailable": "Microphone unavailable — check Windows Privacy → Microphone settings.",
        "msg_uipi_toast": "Target window is elevated (Windows UIPI blocked). Take over manually or click Restart as Admin in Settings.",
        "msg_user_takeover": "You took over, so OceanDive stopped. Ask again to continue.",
        "msg_wake_listening": "Listening — speak your command (no need to repeat the wake word for 15s).",
        "sw_tts": "Speak replies aloud (offline voice; mic paused during playback to avoid echo)",
        "msg_hooks_unavailable": "OceanDive's Windows input hooks are not active, so typing cannot stop it mid-task — only moving the mouse can. Restart OceanDive to restore full protection.",
        "age_now": "now",
        "age_min": "{n}m",
        "age_hour": "{n}h",
        "btn_show_key": "Show",
        "btn_hide_key": "Hide",
        "lbl_mic_device": "Microphone",
        "opt_mic_default": "System default",
        "btn_mic_refresh": "Refresh",
        "mic_none_hint": "No input microphone detected. Check Windows Settings → Privacy & security → Microphone.",
        "api_onboard_hint": "First time? Fill endpoint URL (vision model required), model ID and API key, then Save & Apply. Keys stay only on this PC. Keyless local server? Leave key blank.",
        "capture_size_hint": "Screen size is detected automatically — no need to enter width/height. For 4K screens or tiny buttons, raise max edge (e.g. 1920–2560 px).",
        "grp_about": "About & open-source licenses",
        "about_line_app": "OceanDive 1.0.0 · Apache-2.0 · Derived from MiniSkydive (Apache-2.0)",
        "about_line_sensevoice": "ASR model credit: SenseVoiceSmall by FunAudioLLM / FunASR, Alibaba Group. (FunASR Model License v1.1 — commercial use allowed; keep model name and credit.)",
        "btn_view_licenses": "View open-source notices",
        "win_licenses_title": "Open-source licenses & credits",
        "about_licenses_full": """OceanDive 1.0.0 — Open-source attributions & licenses\n\nMiniSkydive: OceanDive is derived from MiniSkydive (https://github.com/MiG-NJU/MiniSkydive), licensed under Apache-2.0. OceanDive code is licensed under Apache-2.0 (see LICENSE and NOTICE).\n\nSpeech recognition model (SenseVoiceSmall) — required attribution per FunASR Model License v1.1 §2.2:\nSenseVoiceSmall by FunAudioLLM / FunASR, Alibaba Group.\nOriginal model: https://huggingface.co/FunAudioLLM/SenseVoiceSmall\nFunASR Model License v1.1 and SenseVoiceSmall clarification: https://github.com/QwenAudio/SenseVoice/blob/main/MODEL_LICENSE.md\n(Commercial use and ONNX/INT8 use are permitted under the clarification; keep the model name and credit. Full verbatim text in licenses/SenseVoiceSmall-MODEL_LICENSE.md.)\n\nWake-word model (kws-zipformer-zh-en-3M-2025-12-20, k2-fsa / icefall): Apache-2.0.\nModel author's license confirmation: https://github.com/k2-fsa/sherpa-onnx/issues/3802#issuecomment-6052663364\nDocs: https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html\n\nSilero VAD (src/skydive_agent/models/silero_vad.onnx): MIT License, Copyright (c) 2020-present Silero Team.\nUpstream: https://github.com/snakers4/silero-vad — verbatim text in LICENSE.silero.txt next to the model and in licenses/.\n\nPython libraries (installed unmodified via pip from PyPI):\nsherpa-onnx (Apache-2.0), python-multipart (Apache-2.0), onnxruntime (MIT), sounddevice (MIT), comtypes (MIT), mss (MIT), pypinyin (MIT), pydantic (MIT), pillow (MIT-CMU), numpy (BSD-3-Clause with bundled 0BSD/MIT/Zlib/CC0 parts), starlette / uvicorn / websockets / httpx (BSD-3-Clause).\npynput is licensed under LGPL-3.0 and used unmodified as an external pip library (https://github.com/moses-palmer/pynput).\nTTS uses Windows built-in SAPI voices (not redistributed).\n\nYour configured LLM API (e.g. DeepSeek) is governed by that provider's terms. API keys stay only on your PC.""",
    },
    "zh-CN": {
        # Status badges
        "st_listening": "监听中",
        "st_live": "在线",
        "st_hearing": "识别中",
        "st_thinking": "思考中",
        "st_planning": "规划中",
        "st_working": "执行中",
        "st_action": "执行中",
        "st_search": "检索中",
        "st_tool": "工具",
        "st_paused": "已暂停",
        "st_idle": "待机",
        "st_connecting": "同步中",
        "st_reconnecting": "重连中",
        "st_offline": "离线",
        "st_ptt": "按住说话",
        "st_armed": "我在听",
        # Floating bar
        "bar_placeholder": "按住 Right Ctrl 或喊「小助手」说话…",
        "bar_placeholder_busy": "向 OceanDive 提问…",
        "bar_placeholder_paused": "免提已暂停：点 Mic 喊「小助手」，或按住 Right Ctrl",
        "btn_stop": "停止",
        "tip_ink": "屏幕标注与字幕",
        "tip_api": "API 地址、模型与密钥",
        "tip_activity": "最近任务与退出",
        "tip_settings": "设置",
        # Cards & drawers
        "card_reply_kicker": "OceanDive",
        "card_voice_kicker": "实时语音",
        "btn_restart_admin": "以管理员身份重启",
        "drawer_api_title": "API 与模型",
        "lbl_llm_url": "接口地址",
        "lbl_model": "模型名称",
        "lbl_llm_key": "API 密钥",
        "lbl_key_placeholder": "输入密钥",
        "lbl_asr_short": "语音识别",
        "asr_local": "本地识别",
        "asr_remote": "远程接口",
        "btn_all_settings": "全部设置…",
        "btn_save_apply": "保存并应用",
        "drawer_act_title": "最近任务",
        "drawer_act_active": "正在执行",
        "btn_full_history": "完整历史",
        "btn_quit": "退出程序",
        "act_empty": "说出或输入指令后，任务会出现在这里。",
        "shortcut_foot": "Enter   发送       Ctrl + Space   语音       Esc   停止       Esc × 2   暂停",
        "lbl_virtual_cursor": "虚拟 AI 光标",
        "lbl_bottom_caption": "底部字幕",
        "btn_clear_ink": "清除标注",
        # Settings window
        "settings_title": "OceanDive 设置",
        "tab_api": "API 与模型",
        "tab_general": "通用",
        "tab_permissions": "权限",
        "tab_shortcuts": "快捷键",
        "runtime_connected": "服务已连接",
        "runtime_offline": "服务离线",
        "api_title": "API 与模型",
        "grp_llm": "视觉模型与实时接口",
        "lbl_protocol": "协议",
        "ph_key_keep": "已保存，留空可保留原密钥",
        "btn_clear": "清除",
        "grp_asr": "语音识别",
        "lbl_asr_engine": "识别引擎",
        "desc_asr_local": "在本机离线识别语音，无需密钥。",
        "lbl_asr_key": "语音密钥",
        "saved_synced": "设置已生效",
        "saved_local_offline": "已保存到本机，重连后同步",
        "saved_bad_capture": "请输入整数，最长边 640–3840，质量 30–95。",
        "uac_failed": "已取消 UAC 提权或当前环境不支持提权重启。",
        "btn_close": "关闭",
        "grp_lang_theme": "语言与外观",
        "lbl_ui_lang": "界面语言",
        "opt_auto": "跟随系统",
        "lbl_theme": "外观",
        "opt_dark": "深色",
        "opt_light": "浅色",
        "opt_glass": "纯液态玻璃",
        "grp_target": "设备与连接",
        "lbl_target": "控制设备",
        "opt_windows": "Windows 桌面",
        "opt_android": "安卓手机 (ADB)",
        "btn_web_mirror": "打开网页镜像",
        "grp_capture": "屏幕捕获",
        "lbl_cap_edge": "最长边",
        "lbl_cap_quality": "JPEG 质量",
        "grp_behavior": "交互",
        "sw_cursor": "显示虚拟 AI 光标",
        "sw_caption": "用底部字幕显示简短回复和语音转写",
        "perm_mic": "麦克风",
        "perm_mic_desc": "允许桌面应用使用麦克风。",
        "perm_screen": "标注层截图保护",
        "perm_screen_desc": "在截图中隐藏屏幕标注和虚拟光标。",
        "st_enabled": "已开启",
        "perm_uipi": "管理员权限",
        "perm_uipi_std": "操作高权限窗口需要以管理员身份重启。",
        "perm_uipi_elev": "OceanDive 正以管理员身份运行。",
        "st_elevated": "已提权",
        "btn_open_privacy": "打开系统设置",
        "btn_refresh": "刷新状态",
        "hk_voice": "暂停或恢复语音监听",
        "hk_send": "发送指令",
        "hk_esc": "停止当前任务并清除标注",
        "hk_esc2": "暂停语音和屏幕采集",
        # History window
        "hist_title": "OceanDive 任务历史",
        "hist_count": "会话任务（{n}）",
        "btn_clear_done": "清除已完成",
        "hist_empty_title": "暂无任务历史",
        "hist_empty_desc": "说出或输入指令后，可在这里查看执行进度。",
        "btn_rerun": "重新运行",
        "badge_active": "进行中",
        "badge_done": "已完成",
        "badge_stopped": "已停止",
        "note_interrupted": "已中断：与后端的连接断开。",
        "card_warning": "提示",
        "lbl_ws": "实时接口地址",
        "lbl_asr_endpoint": "语音接口地址",
        "lbl_asr_model": "语音模型",
        "ph_model": "输入模型 ID",
        "applying": "正在应用…",
        "perm_group": "Windows 隐私与访问",
        "st_unknown": "未确认",
        "hk_group_bar": "悬浮栏获得焦点时",
        "hk_group_global": "会话连接期间",
        "hk_ptt": "按住说话（其他窗口在前台时也有效）",
        "hk_confirm": "确认或取消高风险操作",
        # 按住说话与语音自检
        "grp_voice": "语音输入",
        "lbl_ptt_key": "按住说话按键",
        "opt_ptt_off": "关闭",
        "btn_voice_test": "麦克风自检",
        "voice_test_hint": "录 2.5 秒并在本机识别。",
        "voice_test_running": "正在录音，请说话…",
        "voice_test_offline": "语音自检失败：{detail}",
        "voice_test_no_model": "语音模型尚未下载，请重新运行安装脚本或检查模型目录。",
        "voice_test_mic_fail": "无法打开麦克风：{detail}",
        "voice_test_ok": "识别结果：“{text}”（{db} dBFS）",
        "voice_test_silent": "没有识别到内容（{db} dBFS）。请检查输入设备和 Windows 麦克风权限。",
        "msg_ptt_too_short": "按键时间太短，请按住按键再说话。",
        "msg_ptt_cancelled": "已取消按住说话。",
        "msg_ptt_no_signal": "按住按键时麦克风没有声音，请检查输入设备和系统麦克风权限。",
        "msg_wake_heard": "唤醒词“{keyword}”",
        # 高风险确认
        "confirm_title": "确认执行这一步？",
        "btn_confirm_enter": "回车 确认",
        "btn_confirm_esc": "Esc 取消",
        "confirm_hint": "回车确认，Esc 取消；也可以直接说“确认”或“取消”。",
        "msg_confirm_offline": "未发送：后端已断开，确认仍在等待，请在重连后再试。",
        "msg_confirm_timeout": "确认已超时，按取消处理。",
        # Runtime notices
        "msg_not_sent": "连接已断开，指令未发送。请在重连后再试。",
        "msg_mic_unavailable": "麦克风不可用——请检查 Windows 隐私设置中的麦克风权限。",
        "msg_uipi_toast": "目标窗口需要管理员权限。请手动操作，或在设置的权限页选择「以管理员身份重启」。",
        "msg_user_takeover": "你已接管，OceanDive 已停止。需要继续请再说一次或再输入一次。",
        "msg_wake_listening": "我在听，请直接说指令（15秒内不用重喊小助手）",
        "sw_tts": "语音播报回复（本机合成，播报时麦克风自动防回声）",
        "msg_hooks_unavailable": "OceanDive 的系统输入钩子未生效，执行任务时键盘无法中断它，只有移动鼠标才能打断。请重启 OceanDive 恢复完整保护。",
        "age_now": "刚刚",
        "age_min": "{n}m",
        "age_hour": "{n}h",
        "btn_show_key": "显示",
        "btn_hide_key": "隐藏",
        "lbl_mic_device": "麦克风设备",
        "opt_mic_default": "系统默认麦克风",
        "btn_mic_refresh": "刷新设备",
        "mic_none_hint": "没有检测到输入设备：请检查麦克风连接，并在 Windows 设置 → 隐私和安全性 → 麦克风 中允许桌面应用访问。",
        "api_onboard_hint": "首次使用只需填三项：支持看图的模型接口地址（如 https://api.deepseek.com/v1）、模型名称、API 密钥，然后点右下角「保存并应用」。密钥只存在你自己电脑本地。本地免密钥服务可留空。",
        "capture_size_hint": "屏幕宽高会自动识别，不用手填。4K 屏幕或按钮图标太小时可把「最长边」调到 1920–2560（越大越清晰但略慢、更费 token）。",
        "grp_about": "关于与开源许可",
        "about_line_app": "OceanDive 1.0.0 · Apache-2.0 · 基于开源项目 MiniSkydive（Apache-2.0）开发",
        "about_line_sensevoice": "语音识别模型署名：SenseVoiceSmall by FunAudioLLM / FunASR, Alibaba Group.（适用 FunASR 模型开源协议 v1.1，允许商用，须保留模型名与署名）",
        "btn_view_licenses": "查看开源协议与第三方署名",
        "win_licenses_title": "开源协议与第三方许可",
        "about_licenses_full": """OceanDive 1.0.0 — 开源协议与第三方署名\n\nMiniSkydive：本项目派生自开源项目 MiniSkydive（https://github.com/MiG-NJU/MiniSkydive，Apache-2.0）。OceanDive 代码采用 Apache-2.0 许可（见 LICENSE 与 NOTICE）。\n\n语音识别模型 SenseVoiceSmall —— 按 FunASR 模型开源协议 v1.1 第 2.2 条必须保留的署名：\nSenseVoiceSmall by FunAudioLLM / FunASR, Alibaba Group.\nOriginal model: https://huggingface.co/FunAudioLLM/SenseVoiceSmall\nFunASR Model License v1.1 and SenseVoiceSmall clarification: https://github.com/QwenAudio/SenseVoice/blob/main/MODEL_LICENSE.md\n（商用说明允许商用及 ONNX/INT8 转换与分发，但须保留模型名并注明出处和作者。协议原文见 licenses/SenseVoiceSmall-MODEL_LICENSE.md。）\n\n唤醒词模型 kws-zipformer-zh-en-3M-2025-12-20（k2-fsa / icefall）：Apache-2.0。\n模型作者许可确认原话出处：https://github.com/k2-fsa/sherpa-onnx/issues/3802#issuecomment-6052663364\n官方文档：https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html\n\nSilero VAD（src/skydive_agent/models/silero_vad.onnx）：MIT License，Copyright (c) 2020-present Silero Team。\n上游：https://github.com/snakers4/silero-vad —— 许可全文见模型同目录 LICENSE.silero.txt 与 licenses/ 目录。\n\n第三方 Python 库（通过 pip 从 PyPI 原样安装，未修改源码）：\nsherpa-onnx（Apache-2.0）、python-multipart（Apache-2.0）、onnxruntime（MIT）、sounddevice（MIT）、comtypes（MIT）、mss（MIT）、pypinyin（MIT）、pydantic（MIT）、pillow（MIT-CMU）、numpy（BSD-3-Clause 及附带的 0BSD/MIT/Zlib/CC0 部分）、starlette / uvicorn / websockets / httpx（BSD-3-Clause）。\npynput 采用 LGPL-3.0 许可证，作为外部依赖原样调用，未内嵌其源码（https://github.com/moses-palmer/pynput）。\n语音播报使用 Windows 系统自带的 SAPI 语音（不随本软件分发）。\n\n你自行配置的视觉大模型接口（如 DeepSeek）受对应服务商条款约束。API 密钥只保存在你自己电脑本地。""",
    },
}


def detect_system_language() -> str:
    """Return 'zh-CN' if OS UI locale looks Chinese, otherwise 'en'."""
    if sys.platform == "win32":
        try:
            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()  # type: ignore[attr-defined]
            if (int(lang_id) & 0x3FF) == 0x04:  # LANG_CHINESE
                return "zh-CN"
            return "en"
        except Exception:
            pass
    try:
        loc = locale.getdefaultlocale()[0] or ""  # noqa: UP028
        if loc.lower().startswith("zh"):
            return "zh-CN"
    except Exception:
        pass
    return "en"


def resolve_language(pref: str | None) -> str:
    norm = str(pref or "").strip()
    if norm in ("zh", "zh-CN", "zh_CN", "zh-Hans"):
        return "zh-CN"
    if norm == "en":
        return "en"
    if norm == "auto":
        return detect_system_language()
    return "en"


def tr(lang: str, key: str, **fmt: Any) -> str:
    resolved = resolve_language(lang)
    table = STRINGS.get(resolved) or STRINGS["en"]
    template = table.get(key) or STRINGS["en"].get(key) or key
    if fmt:
        try:
            return template.format(**fmt)
        except Exception:
            return template
    return template


def status_label_text(lang: str, raw_status: str) -> str:
    low = str(raw_status or "").strip().lower()
    mapping = {
        "listening": "st_listening",
        "live": "st_live",
        "hearing": "st_hearing",
        "thinking": "st_thinking",
        "planning": "st_planning",
        "plan": "st_planning",
        "working": "st_working",
        "action": "st_action",
        "search": "st_search",
        "recall": "st_search",
        "tool": "st_tool",
        "bash": "st_tool",
        "paused": "st_paused",
        "idle": "st_idle",
        "connecting": "st_connecting",
        "reconnecting": "st_reconnecting",
        "offline": "st_offline",
    }
    key = mapping.get(low)
    if key:
        return tr(lang, key)
    if any(tok in low for tok in ("plan", "think")):
        return tr(lang, "st_thinking")
    if any(tok in low for tok in ("search", "recall")):
        return tr(lang, "st_search")
    if any(tok in low for tok in ("tool", "bash")):
        return tr(lang, "st_tool")
    if "action" in low:
        return tr(lang, "st_action")
    return str(raw_status or "").upper()[:12]
