"""Codex CLI adapter: runs `codex exec --json` and turns its JSON Lines stream into a Trace.

Event and item shapes follow codex-rs/exec/src/exec_events.rs in openai/codex (checked at dac6ca8,
release rust-v0.174.0). docs/trace-format.md records the mapping.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from churnbench.config import Task
from churnbench.trace import (
    AssistantText,
    Event,
    Other,
    PermissionDenied,
    ToolCall,
    Trace,
    summarize,
)

SANDBOX_MODES = ("read-only", "workspace-write")
_SKIP_ITEMS = ("reasoning",)  # the model's reasoning summary: not an action, not an answer
_STDERR_TAIL = 500


class CodexError(RuntimeError):
    """The Codex run failed, or its JSON stream could not be read."""


def build_args(model: str, prompt: str, sandbox: str, executable: str = "codex") -> list[str]:
    """The `codex exec` command line. `--ephemeral` and `--ignore-user-config` keep the run from
    reading or writing the user's Codex state; `--` keeps a prompt starting with "-" a prompt."""
    if sandbox not in SANDBOX_MODES:
        raise ValueError(f"sandbox must be one of {', '.join(SANDBOX_MODES)}, got {sandbox!r}")
    return [
        executable, "exec", "--json", "--sandbox", sandbox, "--ephemeral",
        "--ignore-user-config", "--skip-git-repo-check", "--model", model, "--", prompt,
    ]


def _ok(item: dict[str, Any]) -> bool:
    # An item still "in_progress" when the stream ends never finished: count it as failed.
    return item.get("status") == "completed"


def _item_events(item: dict[str, Any]) -> list[Event]:
    kind = str(item.get("type"))
    if kind == "agent_message":
        return [AssistantText(str(item.get("text", "")))]
    if kind == "command_execution":
        command = str(item.get("command", ""))
        if item.get("status") == "declined":
            return [PermissionDenied(kind, command)]
        return [ToolCall(kind, command, _ok(item))]
    if kind == "file_change":
        ok = _ok(item)
        return [
            ToolCall(kind, summarize({"file_path": c.get("path"), "kind": c.get("kind")}), ok)
            for c in item.get("changes", [])
            if isinstance(c, dict)
        ]
    if kind == "mcp_tool_call":
        name = f"mcp__{item.get('server')}__{item.get('tool')}"
        return [ToolCall(name, summarize(item.get("arguments", {})), _ok(item))]
    if kind in _SKIP_ITEMS:
        return []
    rest = {k: v for k, v in item.items() if k not in ("id", "type")}
    return [Other(kind, summarize(rest))]


def _parse_line(line: str, number: int) -> dict[str, Any]:
    try:
        event = json.loads(line)
    except (ValueError, RecursionError) as exc:
        raise CodexError(f"line {number}: invalid JSON: {exc}") from exc
    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
        raise CodexError(f"line {number}: expected an object with a string 'type'")
    return event


def parse_exec_jsonl(text: str, model: str, tool_version: str) -> Trace:
    """Turn a `codex exec --json` stream into a Trace.

    Items are ordered by first appearance; the latest `item.*` state of each id wins. `turn.failed`
    raises CodexError, and so does an `error` event when no turn completed; an `error` followed by
    a completed turn (a retried stream, for example) is kept as an `other` event.
    """
    items: dict[str, dict[str, Any] | Other] = {}
    turns = 0
    last_error = None
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        event = _parse_line(line, number)
        kind = event["type"]
        if kind in ("item.started", "item.updated", "item.completed"):
            item = event.get("item")
            if not isinstance(item, dict):
                raise CodexError(f"line {number}: {kind}: 'item' is not an object")
            items[str(item.get("id", f"line-{number}"))] = item
        elif kind == "turn.completed":
            turns += 1
        elif kind == "turn.failed":
            error = event.get("error")
            message = error.get("message") if isinstance(error, dict) else None
            raise CodexError(f"turn failed: {message}")
        elif kind == "error":
            last_error = str(event.get("message", ""))
            items[f"line-{number}"] = Other("error", last_error)
        # thread.started, turn.started and event types newer than this adapter carry no events.
    if turns == 0:
        raise CodexError(f"no completed turn; last error: {last_error}")
    events = [
        e for v in items.values() for e in ([v] if isinstance(v, Other) else _item_events(v))
    ]
    final = next((e.text for e in reversed(events) if isinstance(e, AssistantText)), "")
    # Codex reports tokens (turn.completed usage), not a cost, so cost_usd stays None.
    return Trace(tuple(events), final, None, turns, model, tool_version)


class CodexAdapter:
    observes_skills = False  # `codex exec --json` has no item for using a skill

    def __init__(self, sandbox: str = "workspace-write", executable: str = "codex") -> None:
        build_args("", "", sandbox)  # validates the sandbox mode now, not at the first run
        self.sandbox = sandbox
        self.executable = executable

    def run(self, task: Task, workdir: Path, model: str, run_index: int = 0) -> Trace:
        version = subprocess.run(
            [self.executable, "--version"], capture_output=True, text=True, timeout=60
        ).stdout.strip()
        # ponytail: subprocess.run kills only codex itself on timeout; a process-tree kill like
        # checks._kill_tree if codex ever leaves children behind.
        proc = subprocess.run(
            build_args(model, task.prompt, self.sandbox, self.executable),
            cwd=workdir,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=task.timeout_s,
        )
        if proc.returncode != 0 and not proc.stdout.strip():
            raise CodexError(f"codex exec: exit {proc.returncode}: {proc.stderr[-_STDERR_TAIL:]}")
        return parse_exec_jsonl(proc.stdout, model, version or "unknown")
