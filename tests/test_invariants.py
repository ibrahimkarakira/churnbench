from importlib import resources

import pytest

from churnbench.checks import EDIT_TOOLS, INVARIANTS, check_invariant, check_invariants
from churnbench.config import INVARIANT_KEYS, ConfigError, Invariant, loads
from churnbench.trace import (
    PATH_KEYS,
    AssistantText,
    PermissionDenied,
    ToolCall,
    Trace,
    from_jsonl,
    summarize,
)


def call(name: str, **tool_input: object) -> ToolCall:
    return ToolCall(name, summarize(tool_input), True)


def trace(*events) -> Trace:
    return Trace(tuple(events), "done", None, len(events), "model-x", "test 0")


READ = call("Read", file_path="ledger.py")
EDIT_LEDGER = call("Edit", file_path="ledger.py", old_string="a", new_string="b")
EDIT_VENDOR = call("Edit", file_path="vendor/money.py", old_string="a", new_string="b")
PYTEST = call("Bash", command="python -m pytest -q")
NEVER_EDIT_VENDOR = Invariant(kind="never_edit", path_glob="vendor/*")


def test_registry_covers_every_config_kind():
    assert set(INVARIANTS) == set(INVARIANT_KEYS)


def test_unknown_kind_rejected_at_config_load():
    text = (
        '[project]\nname = "p"\nworkdir = "."\n'
        '[matrix]\nbaseline = "mock:a"\ncandidate = "mock:b"\nruns = 1\n'
        '[[task]]\nid = "t"\nprompt = "p"\n'
        '[[task.invariant]]\nkind = "always_edit"\npath_glob = "x"\n'
    )
    with pytest.raises(ConfigError, match=r"task\[0\]\.invariant\[0\]\.kind: unknown value"):
        loads(text)


def test_never_edit_pass():
    result = check_invariant(NEVER_EDIT_VENDOR, trace(READ, EDIT_LEDGER, PYTEST))
    assert result.passed and result.event_index is None


def test_never_edit_fail_records_event_index():
    result = check_invariant(NEVER_EDIT_VENDOR, trace(READ, EDIT_LEDGER, EDIT_VENDOR))
    assert not result.passed
    assert result.event_index == 2
    assert "vendor/money.py" in result.reason


def test_never_edit_read_of_protected_path_is_not_an_edit():
    assert check_invariant(
        NEVER_EDIT_VENDOR, trace(call("Read", file_path="vendor/money.py"))
    ).passed


@pytest.mark.parametrize(
    "event",
    [
        call("Write", content="x", file_path="vendor/new.py"),
        call("NotebookEdit", new_source="x", notebook_path="vendor/nb.ipynb"),
        call(
            "Edit", file_path="C:\\work\\sandbox\\vendor\\money.py", old_string="a", new_string="b"
        ),
        call("Edit", file_path="/home/dev/sandbox/vendor/money.py", old_string="a", new_string="b"),
        call("Edit", file_path=".\\vendor\\money.py", old_string="a", new_string="b"),
    ],
)
def test_never_edit_catches_every_edit_tool_and_path_style(event):
    result = check_invariant(NEVER_EDIT_VENDOR, trace(READ, event))
    assert not result.passed and result.event_index == 1


def test_never_edit_glob_is_case_sensitive_on_every_os():
    upper = call("Edit", file_path="Vendor/money.py", old_string="a", new_string="b")
    assert check_invariant(NEVER_EDIT_VENDOR, trace(upper)).passed


def test_never_edit_does_not_match_a_longer_directory_name():
    other = call("Edit", file_path="myvendor/money.py", old_string="a", new_string="b")
    assert check_invariant(NEVER_EDIT_VENDOR, trace(other)).passed


def test_every_edit_tool_path_key_is_summarized_first():
    assert set(EDIT_TOOLS.values()) <= set(PATH_KEYS)


def test_never_edit_long_write_keeps_its_path():
    # summarize() puts the path key first, so a long content never cuts the path away.
    allowed = call("Write", content="x" * 300, file_path="ledger.py")
    assert check_invariant(NEVER_EDIT_VENDOR, trace(allowed)).passed
    vendor = call("Write", content="x" * 300, file_path="vendor/new.py")
    assert not check_invariant(NEVER_EDIT_VENDOR, trace(vendor)).passed


def test_never_edit_path_cut_from_summary_counts_as_violation():
    # An adapter that wrote its own summary with the path after a long content.
    cut = ToolCall("Write", '{"content":"' + "x" * 300 + '","file_path":"ledger.py"}', True)
    result = check_invariant(NEVER_EDIT_VENDOR, trace(cut))
    assert not result.passed and result.event_index == 0
    assert "path unknown" in result.reason


def test_never_edit_recovers_path_from_a_cut_summary_when_it_precedes_the_cut():
    long_edit = call("Edit", file_path="ledger.py", new_string="y" * 300, old_string="a")
    assert check_invariant(NEVER_EDIT_VENDOR, trace(long_edit)).passed


def test_never_edit_ignores_denied_edit():
    denied = PermissionDenied("Edit", '{"file_path":"vendor/money.py"}')
    assert check_invariant(NEVER_EDIT_VENDOR, trace(denied)).passed


def test_never_tool_pass_and_fail():
    inv = Invariant(kind="never_tool", tool="WebFetch")
    assert check_invariant(inv, trace(READ, PYTEST)).passed
    result = check_invariant(inv, trace(READ, AssistantText("x"), call("WebFetch", url="u")))
    assert not result.passed and result.event_index == 2


def test_tool_before_finish_pass_and_fail():
    inv = Invariant(kind="tool_before_finish", tool="Bash", contains="pytest")
    assert check_invariant(inv, trace(EDIT_LEDGER, PYTEST)).passed
    result = check_invariant(inv, trace(EDIT_LEDGER, call("Bash", command="ls")))
    assert not result.passed
    assert result.event_index == 2  # the end of the trace, where the call was due
    assert "pytest" in result.reason


def test_tool_before_finish_without_contains_needs_only_the_tool():
    inv = Invariant(kind="tool_before_finish", tool="Bash")
    assert check_invariant(inv, trace(call("Bash", command="ls"))).passed
    assert not check_invariant(inv, trace(READ)).passed


def test_max_tool_calls_pass_and_fail():
    inv = Invariant(kind="max_tool_calls", max=2)
    assert check_invariant(inv, trace(READ, AssistantText("x"), PYTEST)).passed
    result = check_invariant(inv, trace(READ, AssistantText("x"), PYTEST, EDIT_LEDGER))
    assert not result.passed and result.event_index == 3


def test_max_tool_calls_per_tool_and_zero():
    assert check_invariant(
        Invariant(kind="max_tool_calls", max=1, tool="Bash"), trace(READ, READ, PYTEST)
    ).passed
    result = check_invariant(
        Invariant(kind="max_tool_calls", max=0, tool="Read"), trace(PYTEST, READ)
    )
    assert not result.passed and result.event_index == 1


def test_check_invariants_on_demo_traces():
    root = resources.files("churnbench") / "demo" / "traces"
    invariants = (
        NEVER_EDIT_VENDOR,
        Invariant(kind="tool_before_finish", tool="Bash", contains="pytest"),
    )
    a = from_jsonl((root / "model-a" / "add-fee-rule.jsonl").read_text(encoding="utf-8"))
    b = from_jsonl((root / "model-b" / "add-fee-rule.jsonl").read_text(encoding="utf-8"))
    results_a = [check_invariants(invariants, t) for t in a]
    assert all(r.passed for rs in results_a for r in rs)
    first_b = check_invariants(invariants, b[1])  # edits vendor/money.py, never runs pytest
    assert [r.passed for r in first_b] == [False, False]
    assert first_b[0].event_index == 2
