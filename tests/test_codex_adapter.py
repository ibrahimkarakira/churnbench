"""Codex adapter: command builder and `codex exec --json` parser.

tests/data/codex-exec-sample.jsonl is hand-shaped, not recorded: its event and item shapes follow
codex-rs/exec/src/exec_events.rs at openai/codex dac6ca8 (rust-v0.174.0 was the latest release).
"""

import json
import subprocess
from pathlib import Path

import pytest

from churnbench.adapters.base import Adapter
from churnbench.adapters.codex import CodexAdapter, CodexError, build_args, parse_exec_jsonl
from churnbench.checks import EDIT_TOOLS, _edit_path
from churnbench.config import Task
from churnbench.trace import AssistantText, Other, PermissionDenied, ToolCall, from_json

SAMPLE = (Path(__file__).parent / "data" / "codex-exec-sample.jsonl").read_text(encoding="utf-8")
TASK = Task(id="add-fee-rule", prompt="Add a 2 percent fee to transfers over 1000.", timeout_s=7)


def _lines(*events: dict) -> str:
    return "".join(json.dumps(e) + "\n" for e in events)


def test_golden_args():
    assert build_args("model-b", "-fix it", "workspace-write") == [
        "codex", "exec", "--json", "--sandbox", "workspace-write", "--ephemeral",
        "--ignore-user-config", "--skip-git-repo-check", "--model", "model-b", "--", "-fix it",
    ]
    assert build_args("m", "p", "read-only", executable="codex.cmd")[:5] == [
        "codex.cmd", "exec", "--json", "--sandbox", "read-only",
    ]


@pytest.mark.parametrize("mode", ["danger-full-access", "", "workspace"])
def test_other_sandbox_modes_are_refused(mode):
    with pytest.raises(ValueError, match="sandbox"):
        build_args("m", "p", mode)
    with pytest.raises(ValueError, match="sandbox"):
        CodexAdapter(sandbox=mode)


def test_sample_maps_to_trace():
    trace = parse_exec_jsonl(SAMPLE, model="model-b", tool_version="codex-cli 0.174.0")
    assert trace.events == (
        ToolCall("command_execution", "bash -lc ls", True),
        ToolCall("file_change", '{"file_path":"ledger/fees.py","kind":"update"}', True),
        ToolCall("file_change", '{"file_path":"tests/test_fees.py","kind":"add"}', True),
        ToolCall("command_execution", "bash -lc 'python -m unittest'", False),
        PermissionDenied("command_execution", "bash -lc 'rm -rf vendor'"),
        ToolCall("mcp__docs__search", '{"q":"fee rule"}', True),
        Other("todo_list", '{"items":[{"completed":true,"text":"add the fee rule"}]}'),
        AssistantText("Added the fee rule; tests pass."),
    )
    assert trace.final_text == "Added the fee rule; tests pass."
    assert (trace.turns, trace.cost_usd) == (1, None)
    assert (trace.model, trace.tool_version) == ("model-b", "codex-cli 0.174.0")
    assert from_json(trace.to_json()) == trace  # round-trips through the trace format


def test_file_change_counts_as_an_edit_for_never_edit():
    trace = parse_exec_jsonl(SAMPLE, model="m", tool_version="v")
    change = trace.events[1]
    assert change.name in EDIT_TOOLS and _edit_path(change) == "ledger/fees.py"


def test_unknown_item_type_is_kept_as_other():
    text = _lines(
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"id": "i", "type": "hologram", "beam": 3}},
        {"type": "some.future.event"},
        {"type": "turn.completed", "usage": {}},
    )
    assert parse_exec_jsonl(text, "m", "v").events == (Other("hologram", '{"beam":3}'),)


def test_unfinished_command_is_a_failed_call():
    text = _lines(
        {"type": "item.started", "item": {"id": "c", "type": "command_execution",
                                          "command": "sleep 99", "status": "in_progress"}},
        {"type": "turn.completed", "usage": {}},
    )
    expected = (ToolCall("command_execution", "sleep 99", False),)
    assert parse_exec_jsonl(text, "m", "v").events == expected


def test_turn_failed_raises():
    text = _lines({"type": "turn.started"}, {"type": "turn.failed", "error": {"message": "quota"}})
    with pytest.raises(CodexError, match="turn failed: quota"):
        parse_exec_jsonl(text, "m", "v")


def test_error_event_without_completed_turn_raises():
    text = _lines({"type": "turn.started"}, {"type": "error", "message": "stream closed"})
    with pytest.raises(CodexError, match="stream closed"):
        parse_exec_jsonl(text, "m", "v")


def test_error_event_before_a_completed_turn_is_kept():
    text = _lines({"type": "error", "message": "Reconnecting... 1/5"},
                  {"type": "turn.completed", "usage": {}})
    assert parse_exec_jsonl(text, "m", "v").events == (Other("error", "Reconnecting... 1/5"),)


@pytest.mark.parametrize("bad", ["{nope", "[1]", '{"x":1}'])
def test_malformed_stream_names_the_line(bad):
    with pytest.raises(CodexError, match="line 2"):
        parse_exec_jsonl("\n" + bad + "\n", "m", "v")
    with pytest.raises(CodexError, match="line 1"):
        parse_exec_jsonl(bad + "\n", "m", "v")


def test_run_builds_args_records_version_and_parses(monkeypatch, tmp_path):
    calls = []

    def fake_run(args, **kw):
        calls.append((args, kw))
        out = "codex-cli 0.174.0\n" if args[1:] == ["--version"] else SAMPLE
        return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    adapter: Adapter = CodexAdapter(sandbox="read-only")
    trace = adapter.run(TASK, tmp_path, "model-b")
    assert trace.tool_version == "codex-cli 0.174.0"
    assert len(trace.events) == 8
    exec_args, kw = calls[-1]
    assert exec_args == build_args("model-b", TASK.prompt, "read-only")
    assert kw["cwd"] == tmp_path and kw["timeout"] == 7 and kw["stdin"] is subprocess.DEVNULL


def test_run_nonzero_exit_without_events_raises(monkeypatch, tmp_path):
    def fake_run(args, **kw):
        if args[1:] == ["--version"]:
            return subprocess.CompletedProcess(args, 0, stdout="codex-cli 0.174.0\n", stderr="")
        return subprocess.CompletedProcess(args, 2, stdout="", stderr="error: not logged in\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(CodexError, match="exit 2.*not logged in"):
        CodexAdapter().run(TASK, tmp_path, "model-b")
