# Security Policy / 安全说明

## Reporting a vulnerability / 反馈安全问题

Please open a private report or issue at <https://github.com/moc033702-svg/OceanDive/issues> (or contact the maintainer directly for sensitive vulnerabilities). Do not post live API keys or personal screen captures in public issues.

如遇到安全问题（例如本地端口鉴权绕过、API 密钥泄露路径），请到 <https://github.com/moc033702-svg/OceanDive/issues> 反馈；敏感漏洞请私下联系维护者。**请勿在公开 Issue 中粘贴真实 API Key 或个人屏幕截图。**

## How your API key and data are handled / 密钥与数据保护

- API keys are stored **only locally** in `%LOCALAPPDATA%\MiniSkydive\settings.json` (written when you save Settings in the app) or `.env.local` (optional manual config).
- `.env`, `.env.local`, `settings.json` and `config.live_test.toml` are listed in `.gitignore` and excluded from `scripts/package_dist.py` release archives.
- In the Settings UI, the API key field is masked by default; use the **显示 / Show** toggle to inspect it.
- The local Brain HTTP/WebSocket server binds to `127.0.0.1` only (`config.toml` `[server] host = "127.0.0.1"`). Do not expose port `8790` to the public network.
- Dangerous actions require confirmation and the mouse-takeover guard stops agent actions as soon as you move your mouse.
