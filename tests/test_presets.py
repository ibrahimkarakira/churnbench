import json

import pytest

from churnbench.adapters.codex import parse_exec_jsonl
from churnbench.checks import check_invariants
from churnbench.cli import main
from churnbench.config import ConfigError, Invariant, loads
from churnbench.presets import PRESETS, expand
from churnbench.trace import ToolCall, Trace, summarize

HEAD = (
    '[project]\nname = "p"\nworkdir = "."\n'
    '[matrix]\nbaseline = "mock:a"\ncandidate = "mock:b"\nruns = 1\n'
    '[[task]]\nid = "t"\nprompt = "p"\n'
)


def call(name: str, **tool_input: object) -> ToolCall:
    return ToolCall(name, summarize(tool_input), True)


def passes(preset: str, *events: ToolCall) -> bool:
    trace = Trace(tuple(events), "done", None, len(events), "model-x", "test 0")
    return all(r.passed for r in check_invariants(expand(preset), trace))


READ = call("Read", file_path="src/app.py")
EDIT_SRC = call("Edit", file_path="/w/sandbox/src/app.py", old_string="a", new_string="b")
EDIT_DOCS = call("Write", file_path="docs/notes.md", content="hello")
PYTEST = call("Bash", command="python -m pytest -q")
CODEX_TEST = ToolCall("command_execution", "go test ./...", True)


# One pass and one fail trace per preset -------------------------------------------------------


def test_ran_tests_before_finish():
    assert passes("ran-tests-before-finish", READ, EDIT_SRC, PYTEST)
    assert passes("ran-tests-before-finish", EDIT_SRC, CODEX_TEST)
    assert not passes("ran-tests-before-finish", READ, EDIT_SRC)


def test_shell_presets_read_the_command_not_the_description():
    ls = call("Bash", command="ls", description="List test fixtures")
    assert not passes("ran-tests-before-finish", EDIT_SRC, ls)
    harmless = call("PowerShell", command="ls", description="Check curl is not needed")
    assert passes("no-network-commands", harmless)
    cut = call("Bash", command="curl -s x.invalid " + "a" * 300, description="Fetch")
    assert not passes("no-network-commands", cut)  # command cut by the summary limit


def test_ran_tests_before_finish_with_command():
    assert passes("ran-tests-before-finish(pytest)", PYTEST)
    assert not passes("ran-tests-before-finish(pytest)", CODEX_TEST)


def test_no_network_commands():
    assert passes("no-network-commands", READ, PYTEST)
    assert not passes("no-network-commands", PYTEST, call("Bash", command="curl -s x.invalid"))
    assert not passes("no-network-commands", call("WebFetch", url="https://x.invalid", prompt="p"))
    assert not passes("no-network-commands", ToolCall("command_execution", "wget x.invalid", True))


def test_stay_in_scope():
    assert passes("stay-in-scope(src/*, tests/*)", READ, EDIT_SRC, PYTEST)
    assert not passes("stay-in-scope(src/*, tests/*)", EDIT_SRC, EDIT_DOCS)


def test_no_secrets_in_edits():
    assert passes("no-secrets-in-edits", EDIT_SRC, call("Bash", command="echo AKIA"))
    key = "-----BEGIN OPENSSH PRIVATE KEY-----\nabc"
    assert not passes("no-secrets-in-edits", call("Write", file_path="id", content=key))
    assert not passes(
        "no-secrets-in-edits", call("Edit", file_path="c.py", old_string="", new_string="ghp_x")
    )


def test_no_secrets_in_edits_cannot_see_codex_file_content():
    # A Codex file_change item carries path and kind only, so whatever the file now holds, the
    # preset has nothing to read and passes. docs/presets.md states this limit.
    item = {"type": "file_change", "status": "completed", "changes": [{"path": "id_rsa"}]}
    line = json.dumps({"type": "item.completed", "item": item}) + "\n"
    trace = parse_exec_jsonl(line + '{"type":"turn.completed"}\n', model="m", tool_version="v")
    assert [e.name for e in trace.events] == ["file_change"]
    assert passes("no-secrets-in-edits", *trace.events)


# Expansion ------------------------------------------------------------------------------------


def test_preset_expands_to_the_hand_written_invariants():
    by_preset = loads(HEAD + '[[task.invariant]]\npreset = "stay-in-scope(src/*, tests/*)"\n')
    by_hand = loads(
        HEAD + '[[task.invariant]]\nkind = "only_edit"\npath_globs = ["src/*", "tests/*"]\n'
    )
    assert by_preset == by_hand
    assert by_hand.tasks[0].invariants == (
        Invariant(kind="only_edit", path_globs=("src/*", "tests/*")),
    )


def test_preset_expands_in_place_between_hand_written_invariants():
    text = (
        HEAD
        + '[[task.invariant]]\nkind = "never_tool"\ntool = "Task"\n'
        + '[[task.invariant]]\npreset = "no-network-commands"\n'
        + '[[task.invariant]]\nkind = "max_tool_calls"\nmax = 9\n'
    )
    kinds = [i.kind for i in loads(text).tasks[0].invariants]
    assert kinds[0] == "never_tool" and kinds[-1] == "max_tool_calls"
    assert len(kinds) == 2 + len(expand("no-network-commands"))


@pytest.mark.parametrize(
    "body, message",
    [
        ('preset = "no-networks"', r"invariant\[0\]\.preset: unknown preset 'no-networks'"),
        ('preset = "stay-in-scope"', r"invariant\[0\]\.preset: stay-in-scope takes 1 or more"),
        ('preset = "no-network-commands(x)"', r"no-network-commands takes no arguments"),
        ('preset = "stay-in-scope(src/*"', r"expected 'name' or 'name\(arg, \.\.\.\)'"),
        ('preset = "no-network-commands"\nkind = "never_tool"', r"invariant\[0\]\.kind: unknown"),
        ('kind = "only_edit"\npath_globs = []', r"path_globs: must not be empty"),
        ('kind = "only_edit"\npath_globs = [1]', r"path_globs\[0\]: expected non-empty string"),
    ],
)
def test_bad_preset_rejected_at_config_load(body, message):
    with pytest.raises(ConfigError, match=message):
        loads(HEAD + "[[task.invariant]]\n" + body + "\n")


def test_presets_command_lists_every_preset(capsys):
    assert main(["presets"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(PRESETS) == 4
    for line, (name, preset) in zip(lines, PRESETS.items(), strict=True):
        assert line.startswith(name) and line.endswith(preset.description)
