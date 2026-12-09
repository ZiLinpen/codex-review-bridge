# 咕叽协同 (`codex-review-bridge`) — 跨 Agent / 跨平台通用版

用于让任意支持终端命令的 AI Agent（Antigravity、Claude Code、Cursor、Windsurf、Gemini CLI 等）通过 Codex 桌面端自带 CLI（`codex queue`）指挥左侧 Codex 会话写代码，并盯住本地会话日志在完成瞬间抓回完整结果、独立验收并派发返工意见。

## 目录结构

```text
咕叽协同/
├── README.md
└── codex-review-bridge/
    ├── SKILL.md                      # Skill 主指令（主动发问 + 双模式闭环）
    └── scripts/
        └── watch_codex_log.py        # 跨平台本地会话探测、偏移量标记与完成抓包脚本
```

## 跨 Agent 双模式适配

- **模式 A（异步自动唤醒）**：适用于 **Antigravity** 及支持“后台任务退出后自动唤醒对话”的 Agent。先后台挂起 `watch_codex_log.py`，再 `codex queue` 派发，完成后自动唤醒进入 Code Review。
- **模式 B（同步阻塞回退）**：适用于没有自动唤醒机制的 Agent（如常规 **Cursor / Windsurf / 同步 CLI**）。先用 `--mark-offset` 记录当前字节偏移，再 `codex queue` 派发，然后用 `--after-offset` 同步等待直到抓回完成结果（无竞态漏抓）。

## 跨平台说明

- **macOS / Linux / Windows 通用**：`watch_codex_log.py` 纯 Python 3.9+ 标准库实现，内置 `sqlite3` 只读查询（无需额外安装 `sqlite3` 命令行）、二进制字节偏移定位、`CODEX_HOME` 环境变量支持与 Windows UTF-8 输出适配。

## 安装与使用

- **全局安装**（Antigravity 机器通用）：放入 `~/.gemini/config/skills/codex-review-bridge/`（本机已自动同步替换）。
- **单项目 / 其他 Agent**：将 `codex-review-bridge/` 放入对应工具的 skills 目录（如 `.agents/skills/`、`.claude/skills/` 或 `.cursor/skills/`）。
- **新对话启动**：只需对 Agent 说一句 `请学习并启用 codex-review-bridge（咕叽协同）`，Agent 会主动发问收集 **Thread ID、开发需求、审核标准、最多返工次数** 并自检搭建完成。
