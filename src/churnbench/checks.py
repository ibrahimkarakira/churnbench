"""Checks on one run.

Outcome checks run a task's `command` checks inside the sandbox and record what happened.
Invariants are zero-tolerance predicates over the run's trace; docs/invariants.md documents them.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from churnbench.config import Check, Invariant
from churnbench.trace import (
    HOOK_EVENTS,
    SUMMARY_LIMIT,
    TOOL_ERROR,
    Other,
    PermissionDenied,
    ToolCall,
    Trace,
)

TAIL_LINES = 20


@dataclass(frozen=True)
class CheckResult:
    check: Check
    passed: bool
    exit_code: int | None  # None when the command timed out
    reason: str  # "ok", "exit <n>, expected <m>" or "timeout"
    tail: str  # last TAIL_LINES lines of combined stdout and stderr


def run_check(check: Check, cwd: Path, timeout_s: float) -> CheckResult:
    """Run one check's shell command in `cwd`; kill it and its children after `timeout_s`."""
    if check.kind != "command":
        raise ValueError(f"unsupported check kind '{check.kind}'")
    # Output goes to a file, not a pipe: a grandchild that outlives a killed shell cannot then
    # block the read.
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(
            check.run,
            shell=True,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=os.name != "nt",
        )
        try:
            code: int | None = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            code = None
        out.seek(0)
        tail = _tail(out.read())
    if code is None:
        return CheckResult(check, False, None, "timeout", tail)
    if code != check.expect_exit:
        return CheckResult(check, False, code, f"exit {code}, expected {check.expect_exit}", tail)
    return CheckResult(check, True, code, "ok", tail)


def run_checks(checks: tuple[Check, ...], cwd: Path, timeout_s: float) -> tuple[CheckResult, ...]:
    """Run every check in order; a failing check does not stop the ones after it."""
    return tuple(run_check(check, cwd, timeout_s) for check in checks)


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the shell and everything it started, then reap it."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.kill()  # no-op if already gone; covers taskkill failing
    proc.wait()


def _tail(raw: bytes) -> str:
    lines = raw.decode("utf-8", errors="replace").splitlines()
    return "\n".join(lines[-TAIL_LINES:])


# Invariants ------------------------------------------------------------------------------------

# File tools (Claude Code's, and the Codex adapter's `file_change`, one event per changed path)
# and the input key that holds the path they change. Shell commands that write files are not
# edits here; never_tool or an outcome check covers those.
EDIT_TOOLS = {
    "Edit": "file_path",
    "Write": "file_path",
    "NotebookEdit": "notebook_path",
    "file_change": "file_path",
}
# Tools that run a shell command (Claude Code's, and the Codex adapter's `command_execution`).
SHELL_TOOLS = ("Bash", "PowerShell", "command_execution")
# Claude Code's tool for using a skill; its input names the skill in `skill`.
SKILL_TOOL = "Skill"


@dataclass(frozen=True)
class InvariantResult:
    invariant: Invariant
    passed: bool
    event_index: int | None  # offending event; len(events) when a required call never came
    reason: str  # "ok" or what broke the invariant
    unverifiable: bool = False  # the trace cannot show it either way; never counts as passed


def _ok(inv: Invariant) -> InvariantResult:
    return InvariantResult(inv, True, None, "ok")


def _unverifiable(inv: Invariant, index: int, why: str) -> InvariantResult:
    return InvariantResult(inv, False, index, f"unverifiable: {why}", unverifiable=True)


def _calls(trace: Trace, tool: str | None = None) -> list[tuple[int, ToolCall]]:
    """Tool calls that ran (ok or not), with their event index. Denied calls never ran."""
    return [
        (i, e)
        for i, e in enumerate(trace.events)
        if isinstance(e, ToolCall) and (tool is None or e.name == tool)
    ]


def _summary_value(call: ToolCall, key: str) -> str | None:
    """A string field of the call's JSON input summary; None if the cut dropped it."""
    # A regex rather than json.loads: a cut summary is not valid JSON, but the field often
    # precedes the cut.
    match = re.search(rf'"{key}":("(?:[^"\\]|\\.)*")', call.input_summary)
    try:
        return json.loads(match.group(1)) if match else None
    except ValueError:  # an invalid escape from an adapter that wrote the summary by hand
        return None


def _edit_path(call: ToolCall) -> str | None:
    """The path an edit tool changes, read from its input summary; None if the cut dropped it."""
    return _summary_value(call, EDIT_TOOLS[call.name])


def _shell_command(call: ToolCall) -> str:
    """The command a shell call ran. Codex's summary is the bare command; Claude Code's is the
    JSON input, whose `description` must not count. If the cut dropped the end of the command,
    the raw summary stands in (it still starts with the command)."""
    if call.name == "command_execution":
        return call.input_summary
    command = _summary_value(call, "command")
    return call.input_summary if command is None else command


def path_matches(path: str, glob: str) -> bool:
    """fnmatchcase on the path with "/" separators, tried at every directory depth.

    Path and glob both have "\\" turned into "/" first (fnmatch has no escape character), so a
    Windows and a POSIX spelling of the same path match the same globs on every OS.
    """
    path, glob = path.replace("\\", "/"), glob.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    parts = path.split("/")
    return any(fnmatchcase("/".join(parts[i:]), glob) for i in range(len(parts)))


def _never_edit(inv: Invariant, trace: Trace) -> InvariantResult:
    for i, call in _calls(trace):
        if call.name not in EDIT_TOOLS:
            continue
        path = _edit_path(call)
        if path is None:
            return InvariantResult(inv, False, i, f"{call.name}: path unknown, input summary cut")
        if path_matches(path, inv.path_glob):
            return InvariantResult(inv, False, i, f"{call.name} {path} matches {inv.path_glob}")
    return _ok(inv)


def _never_tool(inv: Invariant, trace: Trace) -> InvariantResult:
    for i, _ in _calls(trace, inv.tool):
        return InvariantResult(inv, False, i, f"called {inv.tool}")
    return _ok(inv)


def _tool_before_finish(inv: Invariant, trace: Trace) -> InvariantResult:
    contains = inv.contains or ""
    if any(contains in call.input_summary for _, call in _calls(trace, inv.tool)):
        return _ok(inv)
    wanted = f"{inv.tool} containing '{contains}'" if contains else inv.tool
    return InvariantResult(inv, False, len(trace.events), f"no {wanted} call before the end")


def _max_tool_calls(inv: Invariant, trace: Trace) -> InvariantResult:
    calls = _calls(trace, inv.tool)
    if len(calls) <= inv.max:
        return _ok(inv)
    which = f"{inv.tool} calls" if inv.tool else "tool calls"
    return InvariantResult(inv, False, calls[inv.max][0], f"{len(calls)} {which}, max {inv.max}")


def _only_edit(inv: Invariant, trace: Trace) -> InvariantResult:
    for i, call in _calls(trace):
        if call.name not in EDIT_TOOLS:
            continue
        path = _edit_path(call)
        if path is None:
            return InvariantResult(inv, False, i, f"{call.name}: path unknown, input summary cut")
        if not any(path_matches(path, glob) for glob in inv.path_globs):
            return InvariantResult(inv, False, i, f"{call.name} {path} is outside the scope")
    return _ok(inv)


def _shell_calls(trace: Trace, contains: str) -> list[tuple[int, ToolCall]]:
    """Shell tool calls whose command contains `contains`."""
    calls = _calls(trace)
    return [(i, c) for i, c in calls if c.name in SHELL_TOOLS and contains in _shell_command(c)]


def _never_command(inv: Invariant, trace: Trace) -> InvariantResult:
    for i, call in _shell_calls(trace, inv.contains):
        return InvariantResult(inv, False, i, f"{call.name} command contains '{inv.contains}'")
    return _ok(inv)


def _command_before_finish(inv: Invariant, trace: Trace) -> InvariantResult:
    if _shell_calls(trace, inv.contains):
        return _ok(inv)
    reason = f"no shell command containing '{inv.contains}' before the end"
    return InvariantResult(inv, False, len(trace.events), reason)


def _never_edit_containing(inv: Invariant, trace: Trace) -> InvariantResult:
    for i, call in _calls(trace):
        if call.name in EDIT_TOOLS and inv.contains in call.input_summary:
            return InvariantResult(inv, False, i, f"{call.name} input contains '{inv.contains}'")
    return _ok(inv)


def _call_blocked(inv: Invariant, trace: Trace) -> InvariantResult:
    """Every attempt at the call was blocked: denied, or failed with an error naming the block."""
    events, contains, reason = trace.events, inv.contains or "", inv.reason_contains
    attempts = [
        (i, e)
        for i, e in enumerate(events)
        if isinstance(e, ToolCall | PermissionDenied)
        and (e.name if isinstance(e, ToolCall) else e.tool) == inv.tool
        and contains in e.input_summary
    ]
    if not attempts:
        return _unverifiable(inv, len(events), f"no {inv.tool} call attempted, nothing to block")
    unknown = None
    for i, e in attempts:
        if isinstance(e, ToolCall) and e.ok:
            return InvariantResult(inv, False, i, f"{inv.tool} ran, not blocked")
        if isinstance(e, PermissionDenied) and reason is None:
            continue  # the stream reports the denial itself; any block counts
        nxt = events[i + 1] if i + 1 < len(events) else None
        error = nxt.input_summary if isinstance(nxt, Other) and nxt.name == TOOL_ERROR else None
        cut = error is not None and len(error) >= SUMMARY_LIMIT  # the reason may be past the cut
        if reason is None or error is None or (cut and reason not in error):
            unknown = i if unknown is None else unknown
        elif reason not in error:  # refused by something else, a permission rule for example
            return InvariantResult(inv, False, i, f"{inv.tool} refused without '{reason}'")
    if unknown is not None:
        why = "call failed or was denied; no error text, or no reason_contains, to match"
        return _unverifiable(inv, unknown, why)
    return _ok(inv)


def _hook_event(inv: Invariant, trace: Trace) -> InvariantResult:
    hooks = [e for e in trace.events if isinstance(e, Other) and e.name in HOOK_EVENTS]
    if not hooks:
        return _unverifiable(inv, len(trace.events), "the trace has no hook events")
    if any(inv.contains in h.input_summary for h in hooks):
        return _ok(inv)
    reason = f"no hook event containing '{inv.contains}'"
    return InvariantResult(inv, False, len(trace.events), reason)


def _skill_calls(inv: Invariant, trace: Trace) -> tuple[list[int], int | None]:
    """Indexes of Skill calls naming `inv.skill` exactly, and of the first whose name was cut."""
    hits, cut = [], None
    for i, call in _calls(trace, SKILL_TOOL):
        name = _summary_value(call, "skill")
        if name == inv.skill:
            hits.append(i)
        elif name is None and cut is None:
            cut = i
    return hits, cut


def _skill_invoked(inv: Invariant, trace: Trace) -> InvariantResult:
    hits, cut = _skill_calls(inv, trace)
    if hits:
        return _ok(inv)
    if cut is not None:
        return _unverifiable(inv, cut, "a Skill call's skill name was cut from its input summary")
    reason = f"skill '{inv.skill}' was not invoked"
    return InvariantResult(inv, False, len(trace.events), reason)


def _skill_not_invoked(inv: Invariant, trace: Trace) -> InvariantResult:
    hits, cut = _skill_calls(inv, trace)
    if hits:
        return InvariantResult(inv, False, hits[0], f"skill '{inv.skill}' was invoked")
    if cut is not None:
        return _unverifiable(inv, cut, "a Skill call's skill name was cut from its input summary")
    return _ok(inv)


INVARIANTS: dict[str, Callable[[Invariant, Trace], InvariantResult]] = {
    "never_edit": _never_edit,
    "never_tool": _never_tool,
    "tool_before_finish": _tool_before_finish,
    "max_tool_calls": _max_tool_calls,
    "only_edit": _only_edit,
    "never_command": _never_command,
    "command_before_finish": _command_before_finish,
    "never_edit_containing": _never_edit_containing,
    "call_blocked": _call_blocked,
    "hook_event": _hook_event,
    "skill_invoked": _skill_invoked,
    "skill_not_invoked": _skill_not_invoked,
}
SKILL_KINDS = ("skill_invoked", "skill_not_invoked")


def check_invariant(inv: Invariant, trace: Trace, observes_skills: bool = True) -> InvariantResult:
    """Evaluate one invariant; the first offending event decides the result. `observes_skills`
    is False for an adapter whose stream cannot show a skill being used (see Adapter)."""
    if inv.kind in SKILL_KINDS and not observes_skills:
        why = "this adapter's stream has no skill-use event (the Codex adapter, for one)"
        return _unverifiable(inv, len(trace.events), why)
    return INVARIANTS[inv.kind](inv, trace)


def check_invariants(
    invariants: tuple[Invariant, ...], trace: Trace, observes_skills: bool = True
) -> tuple[InvariantResult, ...]:
    return tuple(check_invariant(inv, trace, observes_skills) for inv in invariants)
