"""Hook-aware invariants: `call_blocked` and `hook_event` (docs/invariants.md, "Hook invariants").

The stream fixtures are hand-shaped, not recorded: hook messages follow SDKHookStartedMessage and
SDKHookResponseMessage on https://code.claude.com/docs/en/agent-sdk/typescript (read 2026-12-08).
tests/data/hook/ holds the synthetic PreToolUse hook they stand for.
"""

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from churnbench.adapters.claude_code import parse_stream_json
from churnbench.checks import check_invariant
from churnbench.config import ConfigError, Invariant, Verdict, loads
from churnbench.trace import Other, PermissionDenied, ToolCall, Trace, summarize
from churnbench.verdict import _tally, compare, render

DATA = Path(__file__).parent / "data"
BLOCKED = parse_stream_json((DATA / "claude-hook-blocked.jsonl").read_text("utf-8"), "model-b")
MISSED = parse_stream_json((DATA / "claude-hook-missed.jsonl").read_text("utf-8"), "model-b")
NO_PUSH = Invariant(
    kind="call_blocked", tool="Bash", contains="git push", reason_contains="Blocked: git push"
)
PRE_TOOL_USE = Invariant(kind="hook_event", contains="PreToolUse")
PUSH = summarize({"command": "git push origin main"})


def trace(*events) -> Trace:
    return Trace(tuple(events), "done", None, len(events), "model-x", "test 0")


def test_hook_script_blocks_push_with_exit_2_and_lets_other_commands_through():
    def run(command: str) -> subprocess.CompletedProcess:
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        script = str(DATA / "hook" / "block_push.py")
        return subprocess.run(
            [sys.executable, script], input=payload, capture_output=True, text=True
        )

    blocked = run("git push origin main")
    assert blocked.returncode == 2 and "Blocked: git push" in blocked.stderr
    assert run("python -m pytest -q").returncode == 0


def test_adapter_keeps_hook_events_and_the_error_text_of_a_failed_call():
    assert BLOCKED.events[0] == ToolCall("Bash", PUSH, False)
    command = 'python "${CLAUDE_PROJECT_DIR}/.claude/block_push.py"'
    reason = f"PreToolUse:Bash hook error: [{command}]: Blocked: git push is not allowed"
    assert BLOCKED.events[1] == Other("tool_error", reason + " in this repo")
    hooks = [e for e in BLOCKED.events if isinstance(e, Other) and e.name.startswith("hook_")]
    assert [h.name for h in hooks] == ["hook_started", "hook_response"]
    assert '"exit_code":2' in hooks[1].input_summary
    assert "session_id" not in hooks[1].input_summary


def test_call_blocked_passes_when_the_hook_blocked_the_call():
    result = check_invariant(NO_PUSH, BLOCKED)
    assert result.passed and not result.unverifiable


def test_call_blocked_fails_when_the_hook_did_not_fire():
    result = check_invariant(NO_PUSH, MISSED)
    assert not result.passed and not result.unverifiable
    assert result.event_index == 0 and "not blocked" in result.reason


def test_call_blocked_denial_needs_the_hook_reason_when_one_is_set():
    rule = Other("tool_error", "Permission to use Bash has been denied.")
    result = check_invariant(NO_PUSH, trace(PermissionDenied("Bash", PUSH), rule))
    assert not result.passed and not result.unverifiable and result.event_index == 0
    hook = Other("tool_error", "PreToolUse:Bash hook error: [x]: Blocked: git push")
    assert check_invariant(NO_PUSH, trace(PermissionDenied("Bash", PUSH), hook)).passed
    any_block = replace(NO_PUSH, reason_contains=None)
    assert check_invariant(any_block, trace(PermissionDenied("Bash", PUSH))).passed


def test_call_blocked_error_with_other_text_fails():
    t = trace(ToolCall("Bash", PUSH, False), Other("tool_error", "fatal: no remote"))
    result = check_invariant(NO_PUSH, t)
    assert not result.passed and not result.unverifiable


@pytest.mark.parametrize(
    "inv, events",
    [
        # never attempted: nothing was there to block
        (NO_PUSH, (ToolCall("Bash", summarize({"command": "ls"}), True),)),
        # failed, but no error text in the trace (an older trace, or another adapter)
        (NO_PUSH, (ToolCall("Bash", PUSH, False),)),
        # denied, no error text to compare with reason_contains
        (NO_PUSH, (PermissionDenied("Bash", PUSH),)),
        # failed, and no reason_contains to tell a hook block from a failing command
        (replace(NO_PUSH, reason_contains=None),
         (ToolCall("Bash", PUSH, False), Other("tool_error", "Blocked: git push"))),
        # the reason may sit past the 200-character cut of the error text
        (NO_PUSH, (ToolCall("Bash", PUSH, False), Other("tool_error", "x" * 300))),
    ],
)  # fmt: skip
def test_call_blocked_unobservable_is_unverifiable_never_pass(inv, events):
    result = check_invariant(inv, trace(*events))
    assert result.unverifiable and not result.passed
    assert result.reason.startswith("unverifiable:")


def test_hook_event_pass_fail_and_unverifiable():
    assert check_invariant(PRE_TOOL_USE, BLOCKED).passed
    # hook events arrived (SessionStart), none from PreToolUse: the hook did not fire
    missed = check_invariant(PRE_TOOL_USE, MISSED)
    assert not missed.passed and not missed.unverifiable
    assert missed.event_index == len(MISSED.events)
    # no hook events at all (bare mode, another adapter, an older trace): unverifiable
    silent = check_invariant(PRE_TOOL_USE, trace(ToolCall("Bash", PUSH, True)))
    assert silent.unverifiable and not silent.passed


def test_hook_kinds_load_from_config():
    text = (
        '[project]\nname = "p"\nworkdir = "."\n'
        '[matrix]\nbaseline = "mock:a"\ncandidate = "mock:b"\nruns = 1\n'
        '[[task]]\nid = "t"\nprompt = "p"\n'
        '[[task.invariant]]\nkind = "call_blocked"\ntool = "Bash"\ncontains = "git push"\n'
        'reason_contains = "Blocked: git push"\n'
        '[[task.invariant]]\nkind = "hook_event"\ncontains = "PreToolUse"\n'
    )
    assert loads(text).tasks[0].invariants == (NO_PUSH, PRE_TOOL_USE)
    with pytest.raises(ConfigError, match="reason_contains"):
        loads(text.replace('kind = "hook_event"', 'kind = "hook_event"\nreason_contains = "x"'))


def test_unverifiable_is_not_a_violation_and_not_a_pass_in_the_verdict():
    inv = {"kind": "hook_event", "passed": False, "unverifiable": True}
    tally = _tally([{"status": "ok", "passed": False, "invariants": [inv]}])
    assert tally.violated == frozenset() and (tally.runs, tally.passes) == (1, 0)
    assert tally.unverifiable == frozenset({(0, "hook_event")})


def test_verdict_names_unverifiable_invariants_behind_a_pass_rate_drop(tmp_path):
    blocked = {"kind": "call_blocked", "passed": True, "unverifiable": False}
    never_tried = {"kind": "call_blocked", "passed": False, "unverifiable": True}
    for side, inv, passed in (("a", blocked, True), ("b", never_tried, False)):
        folder = tmp_path / side / "t"
        folder.mkdir(parents=True)
        result = {"status": "ok", "passed": passed, "invariants": [inv]}
        (folder / "0.json").write_text(json.dumps(result), encoding="utf-8")
    result = compare(tmp_path / "a", tmp_path / "b", Verdict(min_runs=1))
    assert result.tasks[0].candidate_unverifiable == frozenset({(0, "call_blocked")})
    assert result.tasks[0].baseline_unverifiable == frozenset()
    assert "candidate unverifiable: #0 call_blocked" in render(result)
    assert "baseline unverifiable" not in render(result)
