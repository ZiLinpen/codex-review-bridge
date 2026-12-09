#!/usr/bin/env python3
"""Cross-platform Codex session inspector and rollout completion watcher."""

from __future__ import annotations

import argparse
from collections import deque
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from typing import Any

TERMINAL_EVENT_TYPES = ("task_complete", "turn_aborted", "error")


def _configure_stdio() -> None:
    """Ensure UTF-8 stdout/stderr on Windows and other platforms."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _resolve_codex_home(codex_home_arg: Path | None) -> Path:
    if codex_home_arg is not None:
        return codex_home_arg.expanduser()
    env_home = os.environ.get("CODEX_HOME")
    if env_home:
        return Path(env_home).expanduser()
    return Path.home() / ".codex"


def _connect_readonly_sqlite(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)


def query_recent_threads(codex_home: Path, limit: int) -> list[dict[str, Any]]:
    """List recent threads from state_5.sqlite (fallback: session_index.jsonl)."""
    db_path = codex_home / "state_5.sqlite"
    if db_path.is_file():
        try:
            with _connect_readonly_sqlite(db_path) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT id, cwd, title, updated_at FROM threads "
                    "ORDER BY updated_at DESC LIMIT ?",
                    (max(1, limit),),
                ).fetchall()
                return [
                    {
                        "id": row["id"],
                        "cwd": row["cwd"],
                        "title": row["title"],
                        "updated_at": row["updated_at"],
                    }
                    for row in rows
                ]
        except sqlite3.Error:
            pass

    index_path = codex_home / "session_index.jsonl"
    if index_path.is_file():
        entries: deque[dict[str, Any]] = deque(maxlen=max(1, limit))
        with index_path.open("r", encoding="utf-8", errors="replace") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and obj.get("id"):
                    entries.append(
                        {
                            "id": obj.get("id"),
                            "cwd": obj.get("cwd"),
                            "title": obj.get("thread_name") or obj.get("title"),
                            "updated_at": obj.get("updated_at"),
                        }
                    )
        return list(reversed(entries))

    return []


def lookup_thread_in_db(codex_home: Path, thread_id: str) -> dict[str, Any] | None:
    """Look up a single thread's metadata in state_5.sqlite."""
    db_path = codex_home / "state_5.sqlite"
    if not db_path.is_file():
        return None
    try:
        with _connect_readonly_sqlite(db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT id, cwd, title, updated_at FROM threads WHERE id = ?",
                (thread_id,),
            ).fetchone()
            if row is None:
                return None
            return {
                "id": row["id"],
                "cwd": row["cwd"],
                "title": row["title"],
                "updated_at": row["updated_at"],
            }
    except sqlite3.Error:
        return None


def find_rollout_file(
    sessions_dir: Path, thread_id: str, wait_seconds: float = 15.0
) -> Path:
    """Return the newest rollout JSONL matching thread_id, waiting briefly if needed."""
    deadline = time.monotonic() + max(0.0, wait_seconds)
    while True:
        if sessions_dir.exists():
            matches = list(sessions_dir.rglob(f"*{thread_id}*.jsonl"))
            if matches:
                return max(matches, key=lambda p: p.stat().st_mtime)
        if time.monotonic() >= deadline:
            raise FileNotFoundError(
                f"No rollout JSONL matching '{thread_id}' in {sessions_dir}"
            )
        time.sleep(0.2)


def find_rollout_file_optional(
    sessions_dir: Path, thread_id: str
) -> Path | None:
    if not sessions_dir.exists():
        return None
    matches = list(sessions_dir.rglob(f"*{thread_id}*.jsonl"))
    if not matches:
        return None
    return max(matches, key=lambda p: p.stat().st_mtime)


def _truncate(text: str, limit: int = 200) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 3] + "..."


def _extract_message_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        if item.get("type") in ("input_text", "output_text", "text"):
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                parts.append(text.strip())
    return "\n".join(parts)


def parse_stream_event(obj: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize supported Codex rollout events for --follow mode."""
    top_type = obj.get("type")
    payload = obj.get("payload")
    if not isinstance(payload, dict):
        return None

    timestamp = obj.get("timestamp")
    ordinal = obj.get("ordinal")
    ptype = payload.get("type")

    if top_type == "event_msg":
        if ptype == "task_started":
            return {
                "kind": "task_started",
                "timestamp": timestamp,
                "ordinal": ordinal,
                "turn_id": payload.get("turn_id"),
            }
        if ptype in TERMINAL_EVENT_TYPES:
            return {
                "kind": ptype,
                "timestamp": timestamp,
                "ordinal": ordinal,
                "turn_id": payload.get("turn_id"),
                "duration_ms": payload.get("duration_ms"),
                "message": payload.get("last_agent_message")
                or payload.get("message")
                or payload.get("reason")
                or "",
            }
        return None

    if top_type == "response_item":
        if ptype == "message":
            role = payload.get("role")
            if role not in ("user", "assistant"):
                return None
            text = _extract_message_text(payload.get("content"))
            if not text:
                return None
            return {
                "kind": f"message:{role}",
                "timestamp": timestamp,
                "ordinal": ordinal,
                "role": role,
                "text": text,
            }
        if ptype in ("custom_tool_call", "function_call"):
            raw_input = payload.get("input") or payload.get("arguments") or ""
            if not isinstance(raw_input, str):
                raw_input = json.dumps(raw_input, ensure_ascii=False)
            return {
                "kind": "tool_call",
                "timestamp": timestamp,
                "ordinal": ordinal,
                "name": payload.get("name") or "unknown",
                "input": _truncate(raw_input, 160),
            }

    return None


def format_stream_event(event: dict[str, Any], as_text: bool) -> str:
    """Format a normalized stream event as JSON or human-readable text."""
    if not as_text:
        return json.dumps(event, ensure_ascii=False)

    ts = event.get("timestamp") or "-"
    ord_str = f"#{event['ordinal']}" if event.get("ordinal") is not None else "#-"
    kind = event["kind"]

    if kind == "task_started":
        return f"[{ts}] {ord_str} START turn={event.get('turn_id')}"
    if kind in TERMINAL_EVENT_TYPES:
        dur = event.get("duration_ms")
        dur_str = f" ({dur}ms)" if dur is not None else ""
        msg = _truncate(str(event.get("message") or ""), 240)
        return (
            f"[{ts}] {ord_str} {kind.upper()}{dur_str} "
            f"turn={event.get('turn_id')} msg={msg}"
        )
    if kind.startswith("message:"):
        role = event.get("role", "unknown").upper()
        text = _truncate(str(event.get("text") or ""), 240)
        return f"[{ts}] {ord_str} {role}: {text}"
    if kind == "tool_call":
        return f"[{ts}] {ord_str} TOOL {event.get('name')}: {event.get('input')}"
    return f"[{ts}] {ord_str} {kind}: {json.dumps(event, ensure_ascii=False)}"


class TurnTracker:
    """Track tools and assistant messages within the active turn."""

    def __init__(
        self, thread_id: str, rollout_path: Path, round_num: int | None = None
    ) -> None:
        self.thread_id = thread_id
        self.rollout_path = rollout_path
        self.round_num = round_num
        self.tools_used: list[str] = []
        self.assistant_messages: list[str] = []

    def reset(self) -> None:
        self.tools_used.clear()
        self.assistant_messages.clear()

    def process(self, obj: dict[str, Any]) -> dict[str, Any] | None:
        """Update turn state and return a full result dict on terminal events."""
        top_type = obj.get("type")
        payload = obj.get("payload")
        if not isinstance(payload, dict):
            return None

        ptype = payload.get("type")

        if top_type == "event_msg":
            if ptype == "task_started":
                self.reset()
                return None
            if ptype in TERMINAL_EVENT_TYPES:
                raw_result = (
                    payload.get("last_agent_message")
                    or payload.get("message")
                    or payload.get("reason")
                )
                if not raw_result and self.assistant_messages:
                    raw_result = self.assistant_messages[-1]
                summary: dict[str, Any] = {"status": ptype}
                if self.round_num is not None:
                    summary["round"] = self.round_num
                summary.update(
                    {
                        "thread_id": self.thread_id,
                        "turn_id": payload.get("turn_id"),
                        "timestamp": obj.get("timestamp"),
                        "ordinal": obj.get("ordinal"),
                        "duration_ms": payload.get("duration_ms"),
                        "result": raw_result if raw_result is not None else "",
                        "tools_used": list(self.tools_used),
                        "rollout_path": str(self.rollout_path),
                    }
                )
                return summary
            return None

        if top_type == "response_item":
            if ptype in ("custom_tool_call", "function_call"):
                tool_name = payload.get("name")
                if isinstance(tool_name, str) and tool_name:
                    self.tools_used.append(tool_name)
            elif ptype == "message" and payload.get("role") == "assistant":
                text = _extract_message_text(payload.get("content"))
                if text:
                    self.assistant_messages.append(text)

        return None


def format_captured_result(payload: dict[str, Any], as_text: bool) -> str:
    """Format the captured turn completion payload."""
    if not as_text:
        return json.dumps(payload, ensure_ascii=False, indent=2)

    lines = [f"status: {payload.get('status')}"]
    if "round" in payload:
        lines.append(f"round: {payload.get('round')}")
    lines.extend(
        [
            f"thread_id: {payload.get('thread_id')}",
            f"turn_id: {payload.get('turn_id')}",
            f"timestamp: {payload.get('timestamp')}",
            f"duration_ms: {payload.get('duration_ms')}",
            f"tools_used: {', '.join(payload.get('tools_used') or []) or 'none'}",
            "result:",
            str(payload.get("result") or ""),
        ]
    )
    return "\n".join(lines)


def emit_captured_result(
    payload: dict[str, Any], as_text: bool, output_path: Path | None
) -> None:
    """Print captured payload to stdout and optionally save it to --output."""
    rendered = format_captured_result(payload, as_text)
    print(rendered, flush=True)
    if output_path is not None:
        resolved = output_path.expanduser()
        resolved.parent.mkdir(parents=True, exist_ok=True)
        resolved.write_text(rendered + "\n", encoding="utf-8")


def _decode_json_line(raw_line: bytes) -> dict[str, Any] | None:
    line = raw_line.decode("utf-8", errors="replace").strip()
    if not line:
        return None
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def run_list_threads(args: argparse.Namespace, codex_home: Path) -> int:
    threads = query_recent_threads(codex_home, args.limit)
    if args.text:
        if not threads:
            print("No Codex threads found.", flush=True)
            return 0
        for item in threads:
            print(
                f"{item.get('id')} | cwd={item.get('cwd')} | "
                f"title={item.get('title')}",
                flush=True,
            )
        return 0
    print(json.dumps(threads, ensure_ascii=False, indent=2), flush=True)
    return 0


def run_inspect_thread(
    args: argparse.Namespace, codex_home: Path, sessions_dir: Path
) -> int:
    db_row = lookup_thread_in_db(codex_home, args.thread)
    rollout_path = find_rollout_file_optional(sessions_dir, args.thread)
    current_offset = rollout_path.stat().st_size if rollout_path else None
    info = {
        "thread_id": args.thread,
        "found_in_db": db_row is not None,
        "cwd": db_row.get("cwd") if db_row else None,
        "title": db_row.get("title") if db_row else None,
        "rollout_path": str(rollout_path) if rollout_path else None,
        "current_offset": current_offset,
    }
    if args.text:
        for k, v in info.items():
            print(f"{k}: {v}", flush=True)
    else:
        print(json.dumps(info, ensure_ascii=False, indent=2), flush=True)
    return 0 if (db_row is not None or rollout_path is not None) else 1


def run_latest(args: argparse.Namespace, rollout_path: Path) -> int:
    """Scan rollout_path and immediately emit the most recent completed turn."""
    tracker = TurnTracker(args.thread, rollout_path, args.round)
    latest_payload: dict[str, Any] | None = None

    with rollout_path.open("rb") as f:
        for raw_line in f:
            obj = _decode_json_line(raw_line)
            if obj is None:
                continue
            res = tracker.process(obj)
            if res is not None:
                latest_payload = res

    if latest_payload is None:
        err_payload: dict[str, Any] = {
            "status": "no_completed_turn",
            "thread_id": args.thread,
            "rollout_path": str(rollout_path),
        }
        if args.round is not None:
            err_payload["round"] = args.round
        emit_captured_result(err_payload, args.text, args.output)
        return 1

    emit_captured_result(latest_payload, args.text, args.output)
    return 0


def run_follow(args: argparse.Namespace, rollout_path: Path) -> int:
    """Stream recent and live parsed events until interrupted or --no-follow."""
    history_buf: deque[dict[str, Any]] = deque(maxlen=max(0, args.history))

    with rollout_path.open("rb") as f:
        while True:
            pos = f.tell()
            raw_line = f.readline()
            if not raw_line:
                break
            if not raw_line.endswith(b"\n"):
                f.seek(pos)
                break
            if args.history <= 0:
                continue
            obj = _decode_json_line(raw_line)
            if obj is not None:
                ev = parse_stream_event(obj)
                if ev is not None:
                    history_buf.append(ev)

        print(
            f"[watch_codex_log] mode=follow thread={args.thread} "
            f"file={rollout_path} offset={f.tell()}",
            file=sys.stderr,
            flush=True,
        )

        for ev in history_buf:
            print(format_stream_event(ev, args.text), flush=True)

        if args.no_follow:
            return 0

        buffer = b""
        while True:
            chunk = f.read()
            if chunk:
                buffer += chunk
                while b"\n" in buffer:
                    raw_line, buffer = buffer.split(b"\n", 1)
                    obj = _decode_json_line(raw_line)
                    if obj is None:
                        continue
                    ev = parse_stream_event(obj)
                    if ev is not None:
                        print(format_stream_event(ev, args.text), flush=True)
            time.sleep(args.poll_interval)


def run_wait_and_grab(args: argparse.Namespace, rollout_path: Path) -> int:
    """Tail from EOF or --after-offset and emit full result on completion."""
    tracker = TurnTracker(args.thread, rollout_path, args.round)

    with rollout_path.open("rb") as f:
        if args.after_offset is not None:
            start_offset = max(0, args.after_offset)
            f.seek(start_offset, os.SEEK_SET)
        else:
            f.seek(0, os.SEEK_END)
            start_offset = f.tell()

        round_tag = f" round={args.round}" if args.round is not None else ""
        print(
            f"[watch_codex_log] mode=wait_and_grab{round_tag} "
            f"thread={args.thread} file={rollout_path} "
            f"offset={start_offset} poll={args.poll_interval}s",
            file=sys.stderr,
            flush=True,
        )

        deadline = (
            time.monotonic() + args.timeout
            if args.timeout is not None and args.timeout > 0
            else None
        )
        buffer = b""

        while deadline is None or time.monotonic() < deadline:
            chunk = f.read()
            if chunk:
                buffer += chunk
                while b"\n" in buffer:
                    raw_line, buffer = buffer.split(b"\n", 1)
                    obj = _decode_json_line(raw_line)
                    if obj is None:
                        continue
                    result_payload = tracker.process(obj)
                    if result_payload is not None:
                        emit_captured_result(
                            result_payload, args.text, args.output
                        )
                        return 0
            time.sleep(args.poll_interval)

    timeout_payload: dict[str, Any] = {
        "status": "timeout",
        "thread_id": args.thread,
        "timeout_seconds": args.timeout,
        "rollout_path": str(rollout_path),
    }
    if args.round is not None:
        timeout_payload["round"] = args.round
    emit_captured_result(timeout_payload, args.text, args.output)
    return 124


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Cross-platform Codex session inspector and rollout completion "
            "watcher."
        )
    )
    parser.add_argument(
        "--thread",
        default=None,
        help="Codex thread UUID (required unless --list-threads is set)",
    )
    parser.add_argument(
        "--codex-home",
        type=Path,
        default=None,
        help="Codex home directory (default: $CODEX_HOME or ~/.codex)",
    )
    parser.add_argument(
        "--sessions-dir",
        type=Path,
        default=None,
        help="Override Codex sessions directory (default: <codex-home>/sessions)",
    )
    parser.add_argument(
        "--list-threads",
        action="store_true",
        help="List recent Codex threads from state_5.sqlite and exit",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=5,
        help="Max threads to list with --list-threads (default: 5)",
    )
    parser.add_argument(
        "--inspect-thread",
        action="store_true",
        help="Inspect --thread metadata, cwd, rollout path, and EOF offset",
    )
    parser.add_argument(
        "--mark-offset",
        action="store_true",
        help="Print current rollout EOF byte offset as an integer and exit",
    )
    parser.add_argument(
        "--after-offset",
        type=int,
        default=None,
        help="Start watching from this byte offset (for sync Mode B)",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=0.2,
        help="Polling interval in seconds (default: 0.2)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=300.0,
        help="Timeout in seconds for wait-and-grab mode (default: 300, <=0 disables)",
    )
    parser.add_argument(
        "--round",
        type=int,
        default=None,
        help="Optional round number to include in the output payload",
    )
    parser.add_argument(
        "--latest",
        action="store_true",
        help="Immediately extract and return the most recent completed turn",
    )
    parser.add_argument(
        "--follow",
        action="store_true",
        help="Continuous streaming mode instead of exiting on first completion",
    )
    parser.add_argument(
        "--no-follow",
        action="store_true",
        help="With --follow, print --history events and exit immediately",
    )
    parser.add_argument(
        "--history",
        type=int,
        default=5,
        help="Number of recent events to show in --follow mode (default: 5)",
    )
    parser.add_argument(
        "--text",
        action="store_true",
        help="Output human-readable text instead of JSON",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional file path to also save the captured result",
    )
    return parser


def main() -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args()
    codex_home = _resolve_codex_home(args.codex_home)
    sessions_dir = (
        args.sessions_dir.expanduser()
        if args.sessions_dir is not None
        else codex_home / "sessions"
    )

    try:
        if args.list_threads:
            return run_list_threads(args, codex_home)

        if not args.thread:
            parser.error("--thread is required unless --list-threads is set")

        if args.inspect_thread:
            return run_inspect_thread(args, codex_home, sessions_dir)

        wait_budget = (
            0.0
            if (args.latest or args.no_follow)
            else (min(15.0, args.timeout) if args.timeout > 0 else 15.0)
        )
        rollout_path = find_rollout_file(
            sessions_dir, args.thread, wait_seconds=wait_budget
        )

        if args.mark_offset:
            print(rollout_path.stat().st_size, flush=True)
            return 0
        if args.latest:
            return run_latest(args, rollout_path)
        if args.follow:
            return run_follow(args, rollout_path)
        return run_wait_and_grab(args, rollout_path)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
