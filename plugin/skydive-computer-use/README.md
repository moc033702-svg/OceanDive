# OceanDive Computer Use — MCP Plugin & Skill

Expose **OceanDive**'s computer-use capabilities through an **MCP Stdio Server (`skydive-agent-mcp`)** + **Universal Agent Skill (`SKILL.md`)** + **Antigravity Plugin (`plugin.json`)**, so external coding agents such as **Claude Code**, **Codex CLI**, **Cursor** or **Antigravity** can capture screenshots, move the mouse, click, type and launch apps on Windows 10/11.

Derived from MiniSkydive's MCP plugin (Apache-2.0). The internal plugin/server identifier `skydive-computer-use` and the CLI entry `skydive-agent-mcp` are unchanged by design.

## Install on Windows 10/11

1. Run `windows\install_windows.bat` (or `安装 OceanDive.bat`) once from the repository root so `.venv` and `skydive-agent-mcp.exe` exist.
2. Run PowerShell from the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File .\plugin\install_plugin.ps1 -Mode all
```

Use `-Mode antigravity`, `-Mode codex` or `-Mode claude` to install for just one harness.

## Generic MCP configuration

Any MCP-compatible harness can launch `skydive-agent-mcp` directly (from `.venv\Scripts\skydive-agent-mcp.exe` inside the repository, or after `pip install -e .`):

```json
{
  "mcpServers": {
    "skydive-computer-use": {
      "command": "C:/path/to/OceanDive/.venv/Scripts/skydive-agent-mcp.exe",
      "args": []
    }
  }
}
```

Note: the MCP server controls the local machine — only connect trusted agent harnesses, and keep OceanDive's safety gate enabled.
