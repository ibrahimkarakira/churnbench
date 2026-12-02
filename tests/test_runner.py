import json
import threading
import time
from pathlib import Path

import pytest

from churnbench.cli import main
from churnbench.config import loads
from churnbench.runner import BudgetExceeded, run_matrix
from churnbench.trace import ToolCall, Trace

EXAMPLE = Path(__file__).resolve().parent.parent / "src" / "churnbench" / "demo" / "churnbench.toml"

CONFIG = """
[project]
name = "fake"
workdir = "repo"

[matrix]
baseline = "mock:model-a"
candidate = "mock:model-b"
runs = 3
{budget}

[[task]]
id = "t1"
prompt = "Do it."
  [[task.check]]
  kind = "command"
  run = "exit 0"
  [[task.invariant]]
  kind = "never_tool"
  tool = "Bash"

[[task]]
id = "t2"
prompt = "Do it too."
"""


def trace(model: str, cost: float | None = 0.01, tool: str = "Read") -> Trace:
    return Trace(
        events=(ToolCall(name=tool, input_summary="{}", ok=True),),
        final_text="done",
        cost_usd=cost,
        turns=1,
        model=model,
        tool_version="fake 0",
    )


class CountingAdapter:
    """Records calls and the highest number of runs in flight at once."""

    def __init__(self, delay: float = 0.0, fail: set[tuple[str, int]] = frozenset(), cost=0.01):
        self.delay, self.fail, self.cost = delay, fail, cost
        self.calls: list[tuple[str, str, int]] = []
        self.active = self.peak = 0
        self.lock = threading.Lock()

    def run(self, task, workdir, model, run_index=0):
        with self.lock:
            self.calls.append((model, task.id, run_index))
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            time.sleep(self.delay)
            if (task.id, run_index) in self.fail:
                raise RuntimeError("adapter exploded")
            return trace(model, self.cost, tool="Bash" if model == "model-b" else "Read")
        finally:
            with self.lock:
                self.active -= 1


@pytest.fixture
def setup(tmp_path: Path):
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "a.txt").write_text("a")

    def make(budget: str = ""):
        return loads(CONFIG.format(budget=budget)), tmp_path

    return make


def files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*.json"))


def test_writes_one_file_per_side_task_and_run(setup) -> None:
    cfg, base = setup()
    summary = run_matrix(cfg, CountingAdapter(), base, base / "runs" / "x", jobs=4)
    names = files(base / "runs" / "x")
    assert len(names) == 2 * 2 * 3 == summary.written
    assert "baseline/t1/0.json" in names and "candidate/t2/2.json" in names
    result = json.loads((base / "runs" / "x" / "candidate" / "t1" / "1.json").read_text())
    assert result["status"] == "ok" and result["model"] == "model-b" and result["run"] == 1
    assert result["trace"]["model"] == "model-b"
    assert result["checks"][0]["passed"] is True
    assert result["invariants"][0]["passed"] is False  # model-b calls Bash
    assert result["passed"] is False
    ok = json.loads((base / "runs" / "x" / "baseline" / "t1" / "0.json").read_text())
    assert ok["passed"] is True


def test_rerun_skips_completed_runs(setup) -> None:
    cfg, base = setup()
    out = base / "runs" / "x"
    run_matrix(cfg, CountingAdapter(), base, out)
    again = CountingAdapter()
    summary = run_matrix(cfg, again, base, out)
    assert again.calls == [] and summary.skipped == 12 and summary.written == 0


def test_adapter_exception_is_stored_as_error_and_retried_on_rerun(setup) -> None:
    cfg, base = setup()
    out = base / "runs" / "x"
    summary = run_matrix(cfg, CountingAdapter(fail={("t2", 1)}), base, out)
    assert summary.written == 12 and summary.errors == 2  # t2 run 1 on both sides
    err = json.loads((out / "baseline" / "t2" / "1.json").read_text())
    assert err["status"] == "error" and err["passed"] is False and err["trace"] is None
    assert err["error"] == "RuntimeError: adapter exploded"
    again = CountingAdapter()
    run_matrix(cfg, again, base, out)
    assert sorted(again.calls) == [("model-a", "t2", 1), ("model-b", "t2", 1)]


def test_concurrency_limit_is_honoured(setup) -> None:
    cfg, base = setup()
    adapter = CountingAdapter(delay=0.05)
    run_matrix(cfg, adapter, base, base / "runs" / "x", jobs=2)
    assert adapter.peak == 2


def test_no_temp_files_left_behind(setup) -> None:
    cfg, base = setup()
    out = base / "runs" / "x"
    run_matrix(cfg, CountingAdapter(fail={("t1", 0)}), base, out)
    assert all(p.suffix == ".json" for p in out.rglob("*") if p.is_file())


def test_budget_guard_stops_new_runs_and_raises(setup) -> None:
    cfg, base = setup("max_budget_usd = 0.025")
    out = base / "runs" / "x"
    adapter = CountingAdapter(cost=0.01)
    with pytest.raises(BudgetExceeded, match="0.03 USD spent, budget 0.025 USD"):
        run_matrix(cfg, adapter, base, out, jobs=1)
    assert len(adapter.calls) == 3 and len(files(out)) == 3


def test_unsafe_run_id_is_rejected(capsys) -> None:
    assert main(["run", "--config", str(EXAMPLE), "--id", "../evil"]) == 3
    assert "run id '../evil' is not a plain name" in capsys.readouterr().err


def test_unsafe_task_id_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "repo").mkdir()
    cfg = loads(CONFIG.format(budget="").replace('id = "t2"', 'id = "../t2"'))
    with pytest.raises(ValueError, match="task id '../t2' is not a plain name"):
        run_matrix(cfg, CountingAdapter(), tmp_path, tmp_path / "runs" / "x")


def test_missing_config_exits_3(tmp_path: Path, capsys) -> None:
    assert main(["run", "--config", str(tmp_path / "nope.toml")]) == 3
    assert "cannot read" in capsys.readouterr().err


def test_cli_run_on_demo_config_writes_files_and_resumes(tmp_path: Path, capsys) -> None:
    out = tmp_path / "runs"
    args = ["run", "--config", str(EXAMPLE), "--out", str(out), "--id", "demo"]
    assert main(args) == 0
    assert len(files(out / "demo")) == 2 * 1 * 10
    assert "20 written (0 errors), 0 skipped" in capsys.readouterr().out
    assert main(args) == 0
    assert "0 written (0 errors), 20 skipped" in capsys.readouterr().out


def test_rerun_with_another_adapter_redoes_every_run(setup) -> None:
    class OtherAdapter(CountingAdapter):
        pass

    cfg, base = setup()
    out = base / "runs" / "x"
    run_matrix(cfg, CountingAdapter(), base, out)
    stored = json.loads((out / "baseline" / "t1" / "0.json").read_text())
    assert stored["adapter"] == "CountingAdapter"
    again = OtherAdapter()
    summary = run_matrix(cfg, again, base, out)
    assert len(again.calls) == 12 and summary.skipped == 0


def test_rerun_redoes_runs_whose_config_changed(setup) -> None:
    cfg, base = setup()
    out = base / "runs" / "x"
    run_matrix(cfg, CountingAdapter(), base, out)
    changed = loads(
        CONFIG.format(budget="")
        .replace('candidate = "mock:model-b"', 'candidate = "mock:model-c"')
        .replace('prompt = "Do it too."', 'prompt = "Do it differently."')
    )
    again = CountingAdapter()
    summary = run_matrix(changed, again, base, out)
    # candidate side: new model, every run redone; baseline: only t2, whose prompt changed
    assert sorted(again.calls) == sorted(
        [("model-c", t, n) for t in ("t1", "t2") for n in range(3)]
        + [("model-a", "t2", n) for n in range(3)]
    )
    assert summary.written == 9 and summary.skipped == 3
    stored = json.loads((out / "candidate" / "t1" / "0.json").read_text())
    assert stored["model"] == "model-c"
