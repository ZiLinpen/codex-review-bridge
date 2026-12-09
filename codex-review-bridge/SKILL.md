---
name: codex-review-bridge
description: >-
  Cross-agent, cross-platform orchestration for the "咕叽协同" bounded loop
  ("Codex writes code, reviewing agent inspects and sends revision feedback")
  against a local Codex Desktop session via `codex queue` and local session
  rollout logs. Activate when the user mentions "咕叽协同", provides a Codex
  thread ID (UUID), asks to command Codex Desktop via `codex queue`, asks to
  watch local Codex session logs for completion, or wants to pair Codex coding
  with automated code review. Works in Antigravity (Mode A reactive background
  wakeup) as well as Claude Code, Cursor, Windsurf, and Gemini CLI (Mode A or
  Mode B sync blocking fallback). Upon activation, proactively interview the
  user for any missing setup details (thread ID, coding task, review criteria,
  max revision rounds) before finalizing the bridge and dispatching work.
---

# Codex Review Bridge (咕叽协同)

Use this skill to pair a local Codex Desktop session (code author) with your
agent (code reviewer & orchestrator). It works across Antigravity, Claude Code,
Cursor, Windsurf, and CLI agents on macOS, Windows, and Linux.

## 1. Mandatory Proactive Intake (主动发问收集必要信息)

Immediately upon activating this skill, inspect the user's message and check
whether all four required fields are present:

1. **`THREAD_ID` (Codex 会话 Thread ID / UUID)**
   - If missing, remind the user they can send `请只回复当前会话的 thread ID`
     in the Codex window, or run `--list-threads` to show their 5 most recent
     local Codex sessions so they can pick one.
2. **`TASK` (开发需求与目标范围)**
   - What Codex should implement or modify, and which files/directories it
     targets.
3. **`REVIEW_CRITERIA` (审核标准)**
   - Acceptance checks to verify after each round (functional behavior, type
     check / lint / unit tests, edge cases, code style).
4. **`MAX_ROUNDS` (最多返工次数上限)**
   - Strict upper bound on dispatch-review rounds (recommend `2`–`3` rounds to
     prevent infinite loops).

**Strict gate**: If **any** of the four fields above is missing, **do NOT guess
and do NOT run `codex queue` yet**. Confirm any fields already provided, and ask
concisely for the missing items in a single numbered prompt.

## 2. Cross-Platform Preflight & Bridge Setup (自动搭建与自检)

Once all four fields are collected, resolve `<SKILL_DIR>` (the directory
containing this `SKILL.md` file) and run preflight checks:

1. **Locate `CODEX_BIN`**:
   - **macOS**:
     ```sh
     CODEX_BIN="$(command -v codex 2>/dev/null || echo /Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex)"
     ```
   - **Linux**: `command -v codex`
   - **Windows (PowerShell)**:
     ```powershell
     $CODEX_BIN = (Get-Command codex -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1)
     ```
     (If not in `$env:PATH`, check Codex Desktop app resources for `codex.exe`.)
2. **Inspect thread & verify watcher** (pure Python, no `sqlite3` CLI needed):
   ```sh
   python3 -m py_compile "<SKILL_DIR>/scripts/watch_codex_log.py"
   python3 "<SKILL_DIR>/scripts/watch_codex_log.py" --thread <THREAD_ID> --inspect-thread
   ```
   - If `THREAD_ID` is not found, run `--list-threads --limit 5` and ask the
     user to confirm the right `THREAD_ID` before proceeding.
   - Use the returned `cwd` as `<CWD>` (falling back to the active workspace if
     `cwd` is null).
3. **Select execution mode** based on your runtime environment:
   - **Mode A (Async Reactive Wakeup)** — *Preferred in Antigravity and agents
     where background tasks automatically wake the conversation on exit.*
   - **Mode B (Sync Blocking Fallback)** — *Use in agents without automatic
     background-task wakeup (e.g., standard Cursor / Windsurf / sync CLIs).*
4. **Present "协同通道已搭建完成"** summary (`Thread ID`, `CWD`, `CODEX_BIN`,
   selected mode `Mode A` or `Mode B`, `开发需求`, `审核标准`, `MAX_ROUNDS`),
   then immediately start Round 1 (unless the user asked to pause).

## 3. Dual-Mode Execution Loop (`round = 1 .. MAX_ROUNDS`)

### Mode A — Async Reactive Wakeup (Antigravity / Auto-Wakeup Agents)

1. **Start watcher FIRST in background** so it captures EOF before queueing:
   ```sh
   python3 -u "<SKILL_DIR>/scripts/watch_codex_log.py" \
     --thread <THREAD_ID> --round <ROUND> --timeout 300
   ```
   - In Antigravity `run_command`: set `WaitMsBeforeAsync: 500`,
     `IsDaemon: false`, `NotificationTimeoutSeconds: 180`.
   - Confirm it moved into background cleanly (`offset=...`).
2. **Dispatch via `codex queue`** (`WaitMsBeforeAsync: 10000`):
   ```sh
   "$CODEX_BIN" queue --thread <THREAD_ID> --message '<TASK_OR_FEEDBACK>' -C "<CWD>"
   ```
   - Omit `--resume` on macOS Codex Desktop to avoid harmless daemon warnings.
3. **Stop & wait passively**: Stop calling tools immediately (do **not** poll
   `manage_task` or call `sleep`). Tell the user Round `<ROUND>/<MAX_ROUNDS>`
   is dispatched and waiting for automatic wakeup.

### Mode B — Sync Blocking Fallback (Cursor / Windsurf / Sync Agents)

1. **Bookmark current byte offset FIRST**:
   - macOS / Linux:
     ```sh
     OFFSET=$(python3 "<SKILL_DIR>/scripts/watch_codex_log.py" --thread <THREAD_ID> --mark-offset)
     ```
   - Windows (PowerShell):
     ```powershell
     $OFFSET = python "<SKILL_DIR>/scripts/watch_codex_log.py" --thread <THREAD_ID> --mark-offset
     ```
2. **Dispatch via `codex queue`**:
   ```sh
   "$CODEX_BIN" queue --thread <THREAD_ID> --message '<TASK_OR_FEEDBACK>' -C "<CWD>"
   ```
3. **Wait synchronously from `$OFFSET`** (zero race condition even if Codex
   replies immediately):
   ```sh
   python3 -u "<SKILL_DIR>/scripts/watch_codex_log.py" \
     --thread <THREAD_ID> --round <ROUND> --after-offset "$OFFSET" --timeout 300
   ```

### Independent Code Review (Shared by Mode A & Mode B)

Once the watcher returns the completion JSON:

1. Inspect `status` (`task_complete` vs `turn_aborted` / `error` / `timeout`),
   `tools_used`, and `result`.
2. **Verify independently in `<CWD>`** — never trust Codex's self-report alone:
   - Read modified files (`read_file` / `git diff` / `git status`).
   - Run relevant syntax checks, linters, type checks, or unit tests matching
     `REVIEW_CRITERIA`.
3. Decide next step:
   - **Approved** or **`round >= MAX_ROUNDS`**: Report the final review verdict,
     verified file paths/check results, and stop. Never exceed `MAX_ROUNDS`.
   - **Needs fixes and `round < MAX_ROUNDS`**: Formulate concise, actionable
     feedback (exact file paths, line numbers, root cause, expected fix) and
     loop back to Round `round + 1`.

## 4. Role Boundary & Pitfalls

- **Reviewer role**: By default, do **not** directly edit the code Codex is
  responsible for writing; send concrete revision feedback via `codex queue`.
- **Portable paths**: Never hardcode `~/.gemini/config/skills/...`; always
  resolve `<SKILL_DIR>` relative to this `SKILL.md`.
- **No `sqlite3` CLI dependency**: Use `--inspect-thread` and `--list-threads`
  so preflight works identically on Windows, macOS, and minimal Linux.
- **Python 3.9+ / Windows UTF-8**: `watch_codex_log.py` uses binary byte
  offsets (`"rb"`), `from __future__ import annotations`, and UTF-8 stdio
  reconfiguration.

## 5. Helper Script Quick Reference

- Script: [watch_codex_log.py](./scripts/watch_codex_log.py)
- List 5 most recent Codex threads:
  `python3 "<SKILL_DIR>/scripts/watch_codex_log.py" --list-threads --limit 5`
- Inspect a thread (`cwd`, `title`, `rollout_path`, `current_offset`):
  `python3 "<SKILL_DIR>/scripts/watch_codex_log.py" --thread <THREAD_ID> --inspect-thread`
- Bookmark EOF offset before queueing (Mode B):
  `python3 "<SKILL_DIR>/scripts/watch_codex_log.py" --thread <THREAD_ID> --mark-offset`
- Wait from EOF or `--after-offset` and grab full JSON on completion:
  `python3 -u "<SKILL_DIR>/scripts/watch_codex_log.py" --thread <THREAD_ID> --after-offset <OFFSET>`
- Grab the latest already-completed turn immediately:
  `python3 "<SKILL_DIR>/scripts/watch_codex_log.py" --thread <THREAD_ID> --latest`
- Stream live human-readable log events:
  `python3 -u "<SKILL_DIR>/scripts/watch_codex_log.py" --thread <THREAD_ID> --follow --text`
