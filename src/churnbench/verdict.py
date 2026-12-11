"""Turn stored run results into the upgrade verdict and its exit code.

`compare(baseline_dir, candidate_dir, thresholds)` reads `<dir>/<task>/<n>.json` result files (the
layout `churnbench run` writes under `runs/<id>/<side>/`) and decides per task, in this order:

1. REGRESSION `invariant_violated`: a zero-tolerance invariant fails in some candidate run and in
   no baseline run. Holds at any number of runs.
2. INCONCLUSIVE `too_few_runs`: either side has fewer than `min_runs` ok results.
3. Drop = baseline pass rate - candidate pass rate. If drop >= `min_drop`: REGRESSION
   `pass_rate_drop` when the Holm-adjusted one-sided Fisher p is < `alpha`, else INCONCLUSIVE
   `drop_not_significant`.
4. Otherwise PASS.

The run is REGRESSION if any task is, else INCONCLUSIVE if any task is, else PASS. Error results
(`status: "error"`) are not runs: they are counted and reported, never scored. Rates are compared
as exact fractions, so 10/10 against 8/10 is a drop of exactly 0.2.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from churnbench.config import Verdict
from churnbench.stats import fisher_one_sided, holm

PASS, REGRESSION, INCONCLUSIVE = "PASS", "REGRESSION", "INCONCLUSIVE"
EXIT_CODES = {PASS: 0, REGRESSION: 1, INCONCLUSIVE: 2}
ERROR = 3  # usage or runtime error, including a bad run directory


class RunDirError(ValueError):
    """A run directory is missing, empty or holds a file that is not a run result."""


@dataclass(frozen=True)
class SideTally:
    runs: int  # ok results
    passes: int
    errors: int
    violated: frozenset[tuple[int, str]]  # (position, kind) of invariants failed in any ok run
    # (position, kind) of invariants unverifiable in any ok run: not a violation, but the run
    # cannot pass, so a pass-rate drop may come from these alone (render names them)
    unverifiable: frozenset[tuple[int, str]] = frozenset()


@dataclass(frozen=True)
class TaskVerdict:
    task: str
    verdict: str
    reason: str | None
    baseline_runs: int
    baseline_passes: int
    candidate_runs: int
    candidate_passes: int
    candidate_errors: int
    p_value: float  # Holm-adjusted
    baseline_unverifiable: frozenset[tuple[int, str]] = frozenset()
    candidate_unverifiable: frozenset[tuple[int, str]] = frozenset()


@dataclass(frozen=True)
class CompareResult:
    verdict: str
    tasks: tuple[TaskVerdict, ...]
    thresholds: Verdict

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.verdict]


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RunDirError(f"{path}: cannot read result: {exc}") from exc
    if not isinstance(data, dict) or data.get("status") not in ("ok", "error"):
        raise RunDirError(f"{path}: not a churnbench run result")
    invariants = data.get("invariants") or []
    if (
        not isinstance(data.get("passed", False), bool)
        or not isinstance(invariants, list)
        or not all(
            isinstance(inv, dict)
            and isinstance(inv.get("kind"), str)
            and isinstance(inv.get("passed"), bool)
            for inv in invariants
        )
    ):
        raise RunDirError(f"{path}: malformed run result (passed or invariants)")
    return data


def _tally(results: list[dict[str, Any]]) -> SideTally:
    ok = [r for r in results if r["status"] == "ok"]
    failed = [
        (i, inv.get("kind", "?"), inv.get("unverifiable") is True)
        for r in ok
        for i, inv in enumerate(r.get("invariants") or [])
        if not inv.get("passed", False)
    ]
    return SideTally(
        runs=len(ok),
        passes=sum(r.get("passed") is True for r in ok),
        errors=len(results) - len(ok),
        violated=frozenset((i, kind) for i, kind, unv in failed if not unv),
        unverifiable=frozenset((i, kind) for i, kind, unv in failed if unv),
    )


def read_side(root: Path) -> dict[str, SideTally]:
    """Tally every `<root>/<task>/<n>.json`; raise RunDirError if there is nothing to read."""
    if not root.is_dir():
        raise RunDirError(f"{root}: not a directory")
    tasks = {
        d.name: _tally([_load(f) for f in sorted(d.glob("*.json"))])
        for d in sorted(root.iterdir())
        if d.is_dir() and any(d.glob("*.json"))
    }
    if not tasks:
        raise RunDirError(f"{root}: no results (expected <task>/<n>.json files)")
    return tasks


def _rate(passes: int, runs: int) -> Fraction:
    return Fraction(passes, runs) if runs else Fraction(0)


def _decide(base: SideTally, cand: SideTally, p: float, t: Verdict) -> tuple[str, str | None]:
    if cand.violated - base.violated:
        return REGRESSION, "invariant_violated"
    if min(base.runs, cand.runs) < t.min_runs:
        return INCONCLUSIVE, "too_few_runs"
    # ponytail: no flaky-baseline or interval-width rule yet (docs/verdict.md, "Not yet in the
    # rule"). A Wilson-width rule as written would make 10/10 vs 10/10 INCONCLUSIVE below ~16 runs.
    drop = _rate(base.passes, base.runs) - _rate(cand.passes, cand.runs)
    if drop < Fraction(str(t.min_drop)):
        return PASS, None
    if p < t.alpha:
        return REGRESSION, "pass_rate_drop"
    return INCONCLUSIVE, "drop_not_significant"


def compare(baseline: Path, candidate: Path, thresholds: Verdict) -> CompareResult:
    base_side, cand_side = read_side(Path(baseline)), read_side(Path(candidate))
    empty = SideTally(0, 0, 0, frozenset())
    names = sorted(base_side.keys() | cand_side.keys())
    pairs = [(base_side.get(n, empty), cand_side.get(n, empty)) for n in names]
    raw = [
        fisher_one_sided(b.passes, b.runs - b.passes, c.passes, c.runs - c.passes) for b, c in pairs
    ]
    tasks = []
    for name, (b, c), p in zip(names, pairs, holm(raw), strict=True):
        verdict, reason = _decide(b, c, p, thresholds)
        tasks.append(
            TaskVerdict(
                name,
                verdict,
                reason,
                b.runs,
                b.passes,
                c.runs,
                c.passes,
                c.errors,
                p,
                b.unverifiable,
                c.unverifiable,
            )
        )
    found = {t.verdict for t in tasks}
    overall = REGRESSION if REGRESSION in found else INCONCLUSIVE if INCONCLUSIVE in found else PASS
    return CompareResult(overall, tuple(tasks), thresholds)


def _unverifiable(side: str, found: frozenset[tuple[int, str]]) -> str:
    if not found:
        return ""
    return f", {side} unverifiable: " + ", ".join(f"#{i} {kind}" for i, kind in sorted(found))


def render(result: CompareResult) -> str:
    t = result.thresholds
    lines = [f"thresholds: alpha={t.alpha:g} min_drop={t.min_drop:g} min_runs={t.min_runs}"]
    for task in result.tasks:
        why = f" ({task.reason})" if task.reason else ""
        errors = f", {task.candidate_errors} errors" if task.candidate_errors else ""
        lines.append(
            f"{task.task}: {task.verdict}{why} baseline {task.baseline_passes}/{task.baseline_runs}"
            f" candidate {task.candidate_passes}/{task.candidate_runs}{errors}"
            f" p={task.p_value:.4g}"
            + _unverifiable("baseline", task.baseline_unverifiable)
            + _unverifiable("candidate", task.candidate_unverifiable)
        )
    lines.append(f"VERDICT: {result.verdict} (exit {result.exit_code})")
    return "\n".join(lines)
