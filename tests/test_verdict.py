import json

import pytest

from churnbench.cli import main
from churnbench.config import Verdict
from churnbench.verdict import ERROR, INCONCLUSIVE, PASS, REGRESSION, RunDirError, compare


def write_side(root, task, passes, runs, violated=0, errors=0):
    """Store `runs` ok results (the first `passes` pass, the first `violated` break the
    invariant) plus `errors` error results under root/<task>/<n>.json."""
    folder = root / task
    folder.mkdir(parents=True, exist_ok=True)
    for n in range(runs + errors):
        if n >= runs:
            result = {"task": task, "run": n, "status": "error", "invariants": [], "passed": False}
        else:
            ok = n >= violated
            invariant = {"kind": "never_edit", "passed": ok, "event_index": None, "reason": None}
            result = {
                "task": task,
                "run": n,
                "status": "ok",
                "invariants": [invariant],
                "passed": n < passes and ok,
            }
        (folder / f"{n}.json").write_text(json.dumps(result), encoding="utf-8")
    return root


@pytest.fixture
def sides(tmp_path):
    return tmp_path / "a", tmp_path / "b"


def test_large_drop_is_regression(sides):
    a, b = sides
    write_side(a, "t", 10, 10)
    write_side(b, "t", 4, 10)
    result = compare(a, b, Verdict(min_drop=0.2))
    assert result.verdict == REGRESSION
    assert result.exit_code == 1
    assert result.tasks[0].reason == "pass_rate_drop"


def test_identical_pass_rates_pass(sides):
    a, b = sides
    write_side(a, "t", 10, 10)
    write_side(b, "t", 10, 10)
    result = compare(a, b, Verdict())
    assert (result.verdict, result.exit_code) == (PASS, 0)


def test_too_few_runs_is_inconclusive(sides):
    a, b = sides
    write_side(a, "t", 3, 3)
    write_side(b, "t", 0, 3)
    result = compare(a, b, Verdict())
    assert (result.verdict, result.exit_code) == (INCONCLUSIVE, 2)
    assert result.tasks[0].reason == "too_few_runs"


def test_candidate_only_invariant_violation_is_regression_regardless_of_n(sides):
    a, b = sides
    write_side(a, "t", 1, 1)
    write_side(b, "t", 0, 1, violated=1)
    result = compare(a, b, Verdict(min_runs=5))
    assert (result.verdict, result.exit_code) == (REGRESSION, 1)
    assert result.tasks[0].reason == "invariant_violated"


def test_invariant_violated_on_both_sides_is_not_a_regression(sides):
    a, b = sides
    write_side(a, "t", 9, 10, violated=1)
    write_side(b, "t", 9, 10, violated=1)
    assert compare(a, b, Verdict()).verdict == PASS


def test_drop_exactly_at_min_drop_counts(sides):
    # 10/10 vs 8/10: 1.0 - 0.8 is 0.19999999999999996 in floats; the rule is >= min_drop.
    a, b = sides
    write_side(a, "t", 10, 10)
    write_side(b, "t", 8, 10)
    p = 45 / 190  # Fisher one-sided for [[10, 0], [8, 2]]: C(10,8) / C(20,18)
    assert compare(a, b, Verdict(min_drop=0.2, alpha=p + 1e-9)).verdict == REGRESSION
    # p must be strictly below alpha: exactly alpha is not significant.
    result = compare(a, b, Verdict(min_drop=0.2, alpha=p))
    assert result.verdict == INCONCLUSIVE
    assert result.tasks[0].reason == "drop_not_significant"


def test_small_drop_below_min_drop_passes(sides):
    a, b = sides
    write_side(a, "t", 10, 10)
    write_side(b, "t", 9, 10)
    assert compare(a, b, Verdict(min_drop=0.2)).verdict == PASS


def test_error_results_do_not_count_as_runs(sides):
    a, b = sides
    write_side(a, "t", 10, 10)
    write_side(b, "t", 4, 4, errors=6)
    result = compare(a, b, Verdict(min_runs=5))
    assert result.verdict == INCONCLUSIVE
    assert (result.tasks[0].candidate_runs, result.tasks[0].candidate_errors) == (4, 6)


def test_holm_adjusts_across_tasks(sides):
    # 10/10 vs 6/10 alone: p = 0.0433 < 0.05. Holm over two such tasks doubles the smaller p
    # to 0.0867, so neither drop is significant any more.
    a, b = sides
    for task in ("t1", "t2"):
        write_side(a, task, 10, 10)
        write_side(b, task, 6, 10)
    assert compare(a, b, Verdict()).verdict == INCONCLUSIVE
    write_side(b, "t1", 4, 10)
    assert compare(a, b, Verdict()).verdict == REGRESSION


def test_task_missing_on_one_side_is_inconclusive(sides):
    a, b = sides
    write_side(a, "t", 10, 10)
    write_side(a, "only-a", 10, 10)
    write_side(b, "t", 10, 10)
    result = compare(a, b, Verdict())
    assert result.verdict == INCONCLUSIVE
    assert [t.task for t in result.tasks] == ["only-a", "t"]


def test_regression_wins_over_inconclusive(sides):
    a, b = sides
    write_side(a, "t", 10, 10)
    write_side(b, "t", 2, 10)
    write_side(a, "u", 2, 2)
    write_side(b, "u", 2, 2)
    assert compare(a, b, Verdict()).verdict == REGRESSION


MALFORMED = {
    "bad_json": "{",
    "not_a_dict": "[]",
    "invariants_str": '{"status": "ok", "passed": true, "invariants": "x"}',
    "invariant_not_dict": '{"status": "ok", "passed": true, "invariants": [5]}',
    "invariant_no_kind": '{"status": "ok", "passed": true, "invariants": [{"passed": true}]}',
    "invariant_passed_str": (
        '{"status": "ok", "passed": true, "invariants": [{"kind": "k", "passed": "no"}]}'
    ),
    "passed_str": '{"status": "ok", "passed": "yes", "invariants": []}',
}


def write_bad_side(root, problem):
    if problem == "file":
        root.write_text("x", encoding="utf-8")
    elif problem == "empty":
        root.mkdir()
    elif problem in MALFORMED:
        (root / "t").mkdir(parents=True)
        (root / "t" / "0.json").write_text(MALFORMED[problem], encoding="utf-8")


BAD_DIRS = ["missing", "file", "empty", *MALFORMED]


@pytest.mark.parametrize("problem", BAD_DIRS)
def test_bad_run_dir_raises(sides, problem):
    a, b = sides
    write_side(a, "t", 10, 10)
    write_bad_side(b, problem)
    with pytest.raises(RunDirError):
        compare(a, b, Verdict())


def test_cli_compare_exit_codes(sides, capsys):
    a, b = sides
    write_side(a, "t", 10, 10)
    write_side(b, "t", 4, 10)
    assert main(["compare", str(a), str(b)]) == 1
    assert "VERDICT: REGRESSION (exit 1)" in capsys.readouterr().out
    assert main(["compare", str(a), str(a)]) == 0
    assert main(["compare", str(a), str(b), "--min-drop", "0.7"]) == 0


@pytest.mark.parametrize("problem", BAD_DIRS)
def test_cli_compare_bad_run_dir_exits_3(sides, capsys, problem):
    a, b = sides
    write_side(a, "t", 10, 10)
    write_bad_side(b, problem)
    assert main(["compare", str(a), str(b)]) == ERROR
    assert "error" in capsys.readouterr().err


def test_cli_usage_error_exits_3_not_2(capsys):
    # argparse exits 2 on a usage error, which would read as INCONCLUSIVE in a CI gate.
    with pytest.raises(SystemExit) as exc:
        main(["compare", "only-one"])
    assert exc.value.code == ERROR
    with pytest.raises(SystemExit) as exc:
        main(["compare", "a", "b", "--alpha", "1.5"])
    assert exc.value.code == ERROR
