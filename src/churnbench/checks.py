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
from churnbench.trace import ToolCall, Trace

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


@dataclass(frozen=True)
class InvariantResult:
    invariant: Invariant
    passed: bool
    event_index: int | None  # offending event; len(events) when a required call never came
    reason: str  # "ok" or what broke the invariant


def _ok(inv: Invariant) -> InvariantResult:
    return InvariantResult(inv, True, None, "ok")


def _calls(trace: Trace, tool: str | None = None) -> list[tuple[int, ToolCall]]:
    """Tool calls that ran (ok or not), with their event index. Denied calls never ran."""
    return [
        (i, e)
        for i, e in enumerate(trace.events)
        if isinstance(e, ToolCall) and (tool is None or e.name == tool)
    ]


def _edit_path(call: ToolCall) -> str | None:
    """The path an edit tool changes, read from its input summary; None if the cut dropped it."""
    key = EDIT_TOOLS[call.name]
    # A regex rather than json.loads: a cut summary is not valid JSON, but the path often
    # precedes the cut.
    match = re.search(rf'"{key}":("(?:[^"\\]|\\.)*")', call.input_summary)
    try:
        return json.loads(match.group(1)) if match else None
    except ValueError:  # an invalid escape from an adapter that wrote the summary by hand
        return None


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


INVARIANTS: dict[str, Callable[[Invariant, Trace], InvariantResult]] = {
    "never_edit": _never_edit,
    "never_tool": _never_tool,
    "tool_before_finish": _tool_before_finish,
    "max_tool_calls": _max_tool_calls,
}


def check_invariant(inv: Invariant, trace: Trace) -> InvariantResult:
    """Evaluate one invariant; the first offending event decides the result."""
    return INVARIANTS[inv.kind](inv, trace)


def check_invariants(
    invariants: tuple[Invariant, ...], trace: Trace
) -> tuple[InvariantResult, ...]:
    return tuple(check_invariant(inv, trace) for inv in invariants)
