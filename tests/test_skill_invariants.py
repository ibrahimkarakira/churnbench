"""Skill invariants `skill_invoked` and `skill_not_invoked` (docs/invariants.md, "Skill ...").

The stream fixture is hand-shaped, not recorded: Claude Code invokes a skill through its `Skill`
tool, whose input names it in `skill` (https://code.claude.com/docs/en/plugin-evals, the
"skill-fired" grader, read 2026-12-11). The synthetic skill it stands for is
tests/data/skill/fee-rules/SKILL.md (in a project: .claude/skills/fee-rules/SKILL.md).
"""

import json
from pathlib import Path

import pytest

from churnbench.adapters.claude_code import parse_stream_json
from churnbench.adapters.codex import CodexAdapter
from churnbench.checks import check_invariant, check_invariants
from churnbench.config import ConfigError, Invariant, loads
from churnbench.runner import run_matrix
from churnbench.trace import ToolCall, Trace

DATA = Path(__file__).parent / "data"
INVOKED = parse_stream_json((DATA / "claude-skill-invoked.jsonl").read_text("utf-8"), "model-a")
WITHOUT = parse_stream_json((DATA / "claude-stream-sample.jsonl").read_text("utf-8"), "model-a")
USE = Invariant(kind="skill_invoked", skill="fee-rules")
AVOID = Invariant(kind="skill_not_invoked", skill="fee-rules")


def trace(*events) -> Trace:
    return Trace(tuple(events), "done", None, len(events), "model-x", "test 0")


def test_synthetic_skill_has_the_frontmatter_claude_code_reads():
    text = (DATA / "skill" / "fee-rules" / "SKILL.md").read_text("utf-8")
    assert text.startswith("---\nname: fee-rules\ndescription: ")


def test_parser_keeps_the_skill_name_ahead_of_long_args():
    call = INVOKED.events[0]
    assert isinstance(call, ToolCall) and call.name == "Skill" and call.ok
    assert call.input_summary.startswith('{"skill":"fee-rules",')
    assert len(call.input_summary) == 200  # args were cut, the name was not


def test_skill_invoked_passes_with_the_call_and_fails_without():
    assert check_invariant(USE, INVOKED).passed
    missed = check_invariant(USE, WITHOUT)
    assert not missed.passed and not missed.unverifiable
    assert missed.event_index == len(WITHOUT.events) and "fee-rules" in missed.reason


def test_skill_not_invoked_fails_with_the_call_and_passes_without():
    hit = check_invariant(AVOID, INVOKED)
    assert not hit.passed and not hit.unverifiable and hit.event_index == 0
    assert check_invariant(AVOID, WITHOUT).passed


@pytest.mark.parametrize("name", ["fee", "fee-rules-v2", "Fee-Rules", "ledger:fee-rules"])
def test_skill_names_are_compared_exactly(name):
    t = trace(ToolCall("Skill", f'{{"skill":"{name}"}}', True))
    assert not check_invariant(USE, t).passed
    assert check_invariant(AVOID, t).passed


def test_skill_name_cut_from_the_summary_is_unverifiable():
    t = trace(ToolCall("Skill", '{"args":"' + "x" * 300, True))
    for inv in (USE, AVOID):
        result = check_invariant(inv, t)
        assert result.unverifiable and not result.passed and result.event_index == 0


def test_codex_cannot_show_skills_so_both_kinds_are_unverifiable():
    assert CodexAdapter.observes_skills is False
    for inv in (USE, AVOID):
        result = check_invariants((inv,), WITHOUT, observes_skills=False)[0]
        assert result.unverifiable and not result.passed
        assert "no skill-use event" in result.reason
    other = Invariant(kind="never_tool", tool="Skill")
    assert check_invariants((other,), WITHOUT, observes_skills=False)[0].passed


class BlindAdapter:
    """Stands in for Codex: cannot see skills, returns a trace with no Skill call."""

    observes_skills = False

    def run(self, task, workdir, model, run_index=0):
        return WITHOUT


def test_runner_passes_adapter_skill_blindness_to_the_checks(tmp_path):
    (tmp_path / "repo").mkdir()
    cfg = loads(
        '[project]\nname = "p"\nworkdir = "repo"\n'
        '[matrix]\nbaseline = "mock:a"\ncandidate = "mock:b"\nruns = 1\n'
        '[[task]]\nid = "t"\nprompt = "p"\n'
        '[[task.invariant]]\nkind = "skill_invoked"\nskill = "fee-rules"\n'
        '[[task.invariant]]\nkind = "skill_not_invoked"\nskill = "fee-rules"\n'
    )
    run_matrix(cfg, BlindAdapter(), tmp_path, tmp_path / "out", jobs=1)
    stored = json.loads((tmp_path / "out" / "candidate" / "t" / "0.json").read_text("utf-8"))
    assert [i["kind"] for i in stored["invariants"]] == ["skill_invoked", "skill_not_invoked"]
    for result in stored["invariants"]:
        assert result["unverifiable"] and not result["passed"]
        assert "no skill-use event" in result["reason"]
    assert stored["passed"] is False


def test_skill_kinds_load_from_config():
    text = (
        '[project]\nname = "p"\nworkdir = "."\n'
        '[matrix]\nbaseline = "mock:a"\ncandidate = "mock:b"\nruns = 1\n'
        '[[task]]\nid = "t"\nprompt = "p"\n'
        '[[task.invariant]]\nkind = "skill_invoked"\nskill = "fee-rules"\n'
        '[[task.invariant]]\nkind = "skill_not_invoked"\nskill = "fee-rules"\n'
    )
    assert loads(text).tasks[0].invariants == (USE, AVOID)
    with pytest.raises(ConfigError, match="skill"):
        loads(text.replace('skill = "fee-rules"\n', "", 1))
    with pytest.raises(ConfigError, match="must not be empty"):
        loads(text.replace('skill = "fee-rules"', 'skill = " "', 1))
    with pytest.raises(ConfigError, match="skill"):
        loads(text.replace('kind = "skill_invoked"', 'kind = "never_tool"\ntool = "Bash"', 1))
