"""Claude Code adapter, replay-first: builds the `claude -p` command line and turns its
`--output-format stream-json --verbose` output into a Trace. No live run yet.

Message shapes follow SDKSystemMessage, SDKAssistantMessage, SDKUserMessage,
SDKPermissionDeniedMessage and SDKResultMessage on
https://code.claude.com/docs/en/agent-sdk/typescript (read 2026-12-08). docs/trace-format.md
records the mapping.
"""

from __future__ import annotations

import json
import math
from typing import Any

from churnbench.config import ADAPTER_MODES, AdapterOptions, Task
from churnbench.trace import (
    HOOK_EVENTS,
    TOOL_ERROR,
    AssistantText,
    Event,
    Other,
    PermissionDenied,
    ToolCall,
    Trace,
    summarize,
)

# ponytail: fixed cap, not a config key; add `max_turns` to [adapter.claude-code] when a task needs
# more. The CLI itself has no limit by default.
DEFAULT_MAX_TURNS = 30
_SKIP_BLOCKS = ("thinking", "redacted_thinking")  # reasoning: not an action, not an answer
# Keys dropped from a kept hook message (SDKHookStartedMessage, SDKHookResponseMessage).
# ponytail: hook_progress is not kept; keep it when Notification or SessionEnd hooks need checks.
_HOOK_DROP = ("type", "subtype", "uuid", "session_id", "hook_id")


def _result_text(content: Any) -> str:
    """A tool_result's content as text: a string, or the text blocks of a block list."""
    if isinstance(content, str):
        return content
    blocks = content if isinstance(content, list) else []
    texts = [b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
    return "\n".join(map(str, texts))


class ClaudeCodeError(RuntimeError):
    """The Claude Code run failed, or its stream-json output could not be read."""


def build_args(
    task: Task,
    cfg: AdapterOptions,
    model: str,
    max_turns: int = DEFAULT_MAX_TURNS,
    executable: str = "claude",
) -> list[str]:
    """The `claude -p` command line. The prompt sits right after `-p` because `--allowedTools`
    takes a variable number of values and would swallow a trailing prompt. "project" mode loads
    the repo's CLAUDE.md, skills and hooks (what churnbench tests); "bare" adds `--bare`."""
    if cfg.mode not in ADAPTER_MODES:
        raise ValueError(f"mode must be one of {', '.join(ADAPTER_MODES)}, got {cfg.mode!r}")
    if task.prompt.startswith("-"):
        raise ValueError(f"task {task.id!r}: a prompt starting with '-' would be read as a flag")
    args = [executable, "-p", task.prompt, "--output-format", "stream-json", "--verbose",
            "--include-hook-events", "--model", model]  # fmt: skip
    if cfg.permission_mode:
        args += ["--permission-mode", cfg.permission_mode]
    if cfg.allowed_tools:
        args += ["--allowedTools", *cfg.allowed_tools]
    args += ["--max-turns", str(max_turns), "--no-session-persistence"]
    if cfg.mode == "bare":
        args.append("--bare")
    return args


def _parse_line(line: str, number: int) -> dict[str, Any]:
    try:
        message = json.loads(line)
    except (ValueError, RecursionError) as exc:
        raise ClaudeCodeError(f"line {number}: invalid JSON: {exc}") from exc
    if not isinstance(message, dict) or not isinstance(message.get("type"), str):
        raise ClaudeCodeError(f"line {number}: expected an object with a string 'type'")
    return message


def _blocks(message: dict[str, Any], number: int) -> list[dict[str, Any]]:
    body = message.get("message")
    content = body.get("content") if isinstance(body, dict) else None
    if message["type"] == "user" and isinstance(content, str):
        return []  # a plain-text user turn carries no tool results
    if not isinstance(content, list) or not all(isinstance(b, dict) for b in content):
        raise ClaudeCodeError(f"line {number}: {message['type']}: 'message.content' is not a list")
    return content


def parse_stream_json(text: str, model: str) -> Trace:
    """Turn a `claude -p --output-format stream-json --verbose` stream into a Trace.

    A `tool_use` block becomes a `tool_call` whose `ok` comes from its `tool_result` block's
    `is_error` (no result at all counts as failed). A call listed in the result message's
    `permission_denials` (authoritative) or in a streamed `permission_denied` system message
    (best-effort) becomes `permission_denied` instead. A failed or denied call is followed by a
    TOOL_ERROR `other` event with its result text; `hook_started`/`hook_response` messages are kept
    as `other` events. An error result, or no result, raises.
    """
    slots: list[Event | str] = []  # a str is a tool_use id, resolved once the stream is read
    uses: dict[str, tuple[str, str]] = {}  # id -> (name, input summary)
    errors: dict[str, bool] = {}  # id -> is_error of its tool_result
    texts: dict[str, str] = {}  # id -> text of its tool_result
    denied: set[str] = set()
    version = "unknown"
    result = None
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        message = _parse_line(line, number)
        kind, subtype = message["type"], message.get("subtype")
        if kind == "system" and subtype == "init":
            version = str(message.get("claude_code_version") or "unknown")
        elif kind == "system" and subtype == "permission_denied":
            denied.add(str(message.get("tool_use_id")))
        elif kind == "system" and subtype in HOOK_EVENTS:
            rest = {k: v for k, v in message.items() if k not in _HOOK_DROP}
            slots.append(Other(subtype, summarize(rest)))
        elif kind == "assistant":
            for block in _blocks(message, number):
                btype = str(block.get("type"))
                if btype == "text":
                    slots.append(AssistantText(str(block.get("text", ""))))
                elif btype == "tool_use":
                    use_id = str(block.get("id", f"line-{number}"))
                    uses[use_id] = (str(block.get("name")), summarize(block.get("input", {})))
                    slots.append(use_id)
                elif btype not in _SKIP_BLOCKS:
                    rest = {k: v for k, v in block.items() if k not in ("id", "type")}
                    slots.append(Other(btype, summarize(rest)))
        elif kind == "user":
            for block in _blocks(message, number):
                if block.get("type") == "tool_result":
                    use_id = str(block.get("tool_use_id"))
                    errors[use_id] = block.get("is_error") is True
                    texts[use_id] = _result_text(block.get("content"))
        elif kind == "result":
            result = message
        # stream_event, other system subtypes and newer message types carry no events.
    if result is None:
        raise ClaudeCodeError("no result message: the run ended early")
    if result.get("is_error") or result.get("subtype") != "success":
        detail = "; ".join(map(str, result.get("errors") or [result.get("result") or ""]))
        raise ClaudeCodeError(f"run failed: {result.get('subtype')}: {detail}")
    for denial in result.get("permission_denials") or []:
        if not isinstance(denial, dict):
            raise ClaudeCodeError("result: permission_denials entry is not an object")
        use_id = str(denial.get("tool_use_id"))
        denied.add(use_id)
        if use_id not in uses:  # denied before the stream showed the call: keep it, at the end
            uses[use_id] = (str(denial.get("tool_name")), summarize(denial.get("tool_input", {})))
            slots.append(use_id)
    events: list[Event] = []
    for slot in slots:
        if not isinstance(slot, str):
            events.append(slot)
            continue
        name, summary = uses[slot]
        if slot in denied:
            events.append(PermissionDenied(name, summary))
        else:
            events.append(ToolCall(name, summary, slot in errors and not errors[slot]))
        if errors.get(slot):  # the error text, for call_blocked to match a hook's reason
            events.append(Other(TOOL_ERROR, texts[slot]))
    cost, turns = result.get("total_cost_usd"), result.get("num_turns", 0)
    if type(turns) is not int or turns < 0:
        raise ClaudeCodeError(f"result: num_turns must be an integer >= 0, got {turns!r}")
    if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
        cost = None  # the trace format only stores a finite cost >= 0
    return Trace(
        events=tuple(events),
        final_text=str(result.get("result") or ""),
        cost_usd=None if cost is None else float(cost),
        turns=turns,
        model=model,
        tool_version=version,
    )
