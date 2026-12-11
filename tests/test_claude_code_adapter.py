"""Claude Code adapter: command builder and `--output-format stream-json --verbose` parser.

tests/data/claude-stream-sample.jsonl is hand-shaped, not recorded: its message shapes follow the
SDKSystemMessage, SDKAssistantMessage, SDKUserMessage, SDKPermissionDeniedMessage and
SDKResultMessage types on https://code.claude.com/docs/en/agent-sdk/typescript (read 2026-12-08).
"""

import json
from pathlib import Path

import pytest

from churnbench.adapters.claude_code import ClaudeCodeError, build_args, parse_stream_json
from churnbench.config import AdapterOptions, Task
from churnbench.trace import AssistantText, Other, PermissionDenied, ToolCall, from_json

SAMPLE = (Path(__file__).parent / "data" / "claude-stream-sample.jsonl").read_text(encoding="utf-8")
TASK = Task(id="add-fee-rule", prompt="Add a 2 percent fee to transfers over 1000.")
OPTS = AdapterOptions(
    mode="project", permission_mode="dontAsk", allowed_tools=("Read", "Bash(python -m pytest *)")
)


def _lines(*messages: dict) -> str:
    return "".join(json.dumps(m) + "\n" for m in messages)


def _result(**extra) -> dict:
    return {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
            "result": "done", "total_cost_usd": 0.01, "permission_denials": [], **extra}


def test_golden_args_project_mode():
    assert build_args(TASK, OPTS, "model-a", max_turns=12) == [
        "claude", "-p", TASK.prompt, "--output-format", "stream-json", "--verbose",
        "--include-hook-events", "--model", "model-a", "--permission-mode", "dontAsk",
        "--allowedTools", "Read", "Bash(python -m pytest *)",
        "--max-turns", "12", "--no-session-persistence",
    ]  # fmt: skip


def test_bare_mode_adds_bare_and_unset_options_are_left_out():
    args = build_args(TASK, AdapterOptions(mode="bare"), "m", executable="claude.cmd")
    assert args[0] == "claude.cmd" and args[-1] == "--bare"
    assert "--permission-mode" not in args and "--allowedTools" not in args
    assert "--bare" not in build_args(TASK, OPTS, "m")


@pytest.mark.parametrize("prompt", ["-fix it", "--help"])
def test_prompt_that_reads_as_a_flag_is_refused(prompt):
    with pytest.raises(ValueError, match="prompt"):
        build_args(Task(id="t", prompt=prompt), OPTS, "m")


def test_sample_maps_to_trace():
    trace = parse_stream_json(SAMPLE, model="model-a")
    assert trace.events == (
        AssistantText("I will run the tests first."),
        ToolCall("Bash", '{"command":"python -m pytest -q"}', False),
        Other("tool_error", "1 failed"),  # a failed or denied call's error text follows it
        ToolCall("Edit", '{"file_path":"ledger.py","new_string":"b","old_string":"a"}', True),
        PermissionDenied("Bash", '{"command":"rm -rf vendor"}'),
        Other("tool_error", "Permission to use Bash has been denied."),
        # Denied on the hook path: only the result's permission_denials list records it.
        PermissionDenied("Write", '{"file_path":"vendor/money.py","content":"x"}'),
        Other("tool_error", "Blocked by hook"),
        ToolCall("Bash", '{"command":"python -m pytest -q"}', True),
        AssistantText("Added the fee rule; tests pass."),
    )
    assert trace.final_text == "Added the fee rule; tests pass."
    assert (trace.turns, trace.cost_usd) == (7, 0.0421)
    assert (trace.model, trace.tool_version) == ("model-a", "2.1.300")
    assert from_json(trace.to_json()) == trace


def test_streamed_denial_counts_without_the_result_list():
    text = _lines(
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "a", "name": "Bash", "input": {"command": "rm x"}}]}},
        {"type": "system", "subtype": "permission_denied", "tool_name": "Bash",
         "tool_use_id": "a", "message": "no"},
        _result(),
    )
    assert parse_stream_json(text, "m").events == (PermissionDenied("Bash", '{"command":"rm x"}'),)


def test_tool_use_without_result_is_a_failed_call_and_missing_init_is_unknown():
    text = _lines(
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "a", "name": "Read", "input": {"file_path": "a.py"}},
            {"type": "server_tool_use", "id": "b", "name": "web_search"}]}},
        _result(),
    )
    trace = parse_stream_json(text, "m")
    assert trace.events == (
        ToolCall("Read", '{"file_path":"a.py"}', False),
        Other("server_tool_use", '{"name":"web_search"}'),
    )
    assert trace.tool_version == "unknown"


def test_error_result_raises():
    text = _lines(_result(subtype="error_max_turns", is_error=True, errors=["max turns 3"]))
    with pytest.raises(ClaudeCodeError, match="error_max_turns.*max turns 3"):
        parse_stream_json(text, "m")


def test_missing_result_raises():
    with pytest.raises(ClaudeCodeError, match="no result message"):
        parse_stream_json(_lines({"type": "system", "subtype": "init"}), "m")


@pytest.mark.parametrize(
    "bad",
    ["{nope", "[1]", '{"x":1}', '{"type":"assistant","message":{"content":"text"}}'],
)
def test_malformed_line_is_reported_with_its_number(bad):
    with pytest.raises(ClaudeCodeError, match="line 2"):
        parse_stream_json(_lines({"type": "system", "subtype": "init"}) + bad + "\n", "m")
