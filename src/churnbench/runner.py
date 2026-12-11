"""Run the task x side x run matrix and store one JSON result per run.

Layout: `<out>/<side>/<task id>/<n>.json`, n 0-based. Each file is written to a temp file in the
same directory and moved into place with os.replace, so a file either exists complete or not at
all. A rerun skips every stored ok result whose fingerprint (executing adapter class, side
adapter and model, task definition, overlay path) still matches; errors and stale results are
redone. An adapter or sandbox exception becomes an error result (`status: "error"`), never a
crash of the whole matrix.

Result keys: schema_version, side, task, run, model, adapter (class that ran it), fingerprint,
status ("ok" | "error"), error (null or "<ExceptionType>: <message>"), trace (Trace.to_dict() or
null), checks, invariants, passed (ok, every outcome check and every invariant passed).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from churnbench.adapters.base import Adapter
from churnbench.checks import check_invariants, run_checks
from churnbench.config import SIDES, Config, Side, Task
from churnbench.sandbox import sandbox

RESULT_SCHEMA_VERSION = 1
_PLAIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class BudgetExceeded(RuntimeError):
    """Recorded cost passed matrix.max_budget_usd; runs not yet started were not run."""


@dataclass(frozen=True)
class RunSummary:
    written: int  # results stored this time, error results included
    skipped: int
    errors: int  # how many of `written` are error results


def plain_name(name: str, what: str) -> str:
    """Reject anything that could leave its directory when used as a path part."""
    if not _PLAIN.fullmatch(name):
        raise ValueError(f"{what} '{name}' is not a plain name (letters, digits, '.', '_', '-')")
    return name


class _Budget:
    """Budget guard stub: sums trace cost_usd; no new run starts once the sum passes the cap."""

    def __init__(self, limit: float | None) -> None:
        self.limit, self.spent, self.lock = limit, 0.0, threading.Lock()

    def add(self, cost: float | None) -> None:
        with self.lock:
            self.spent += cost or 0.0

    @property
    def exceeded(self) -> bool:
        return self.limit is not None and self.spent > self.limit


def fingerprint(side: Side, task: Task, overlay: str | None, adapter: str) -> str:
    """Hash of what a run depends on, so a resume never keeps a stale result. `adapter` is the
    class that executes the run: a replayed result must never pass for a live one."""
    # ponytail: hashes the overlay path, not its files; hash the tree if overlays change in place.
    data = {"side": asdict(side), "task": asdict(task), "overlay": overlay, "adapter": adapter}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _completed(path: Path, fp: str) -> bool:
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        return stored.get("status") == "ok" and stored.get("fingerprint") == fp
    except (OSError, ValueError, AttributeError):
        return False


def _write_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2, allow_nan=False)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _execute(task: Task, adapter: Adapter, model: str, n: int, workdir: Path, overlay: Path | None):
    with sandbox(workdir, overlay) as work:
        trace = adapter.run(task, work, model, run_index=n)
        checks = run_checks(task.checks, work, task.timeout_s)
    observes_skills = getattr(adapter, "observes_skills", True)
    return trace, checks, check_invariants(task.invariants, trace, observes_skills)


def _run_one(task, side, n, model, fp, adapter, workdir, overlay, budget) -> dict[str, Any]:
    result: dict[str, Any] = {
        "schema_version": RESULT_SCHEMA_VERSION,
        "side": side,
        "task": task.id,
        "run": n,
        "model": model,
        "adapter": type(adapter).__name__,
        "fingerprint": fp,
        "status": "ok",
        "error": None,
        "trace": None,
        "checks": [],
        "invariants": [],
        "passed": False,
    }
    try:
        trace, checks, invariants = _execute(task, adapter, model, n, workdir, overlay)
    except Exception as exc:  # stored, not raised: one bad run must not sink the matrix
        return {**result, "status": "error", "error": f"{type(exc).__name__}: {exc}"}
    budget.add(trace.cost_usd)
    return {
        **result,
        "trace": trace.to_dict(),
        "checks": [
            {
                "run": c.check.run,
                "expect_exit": c.check.expect_exit,
                "passed": c.passed,
                "exit_code": c.exit_code,
                "reason": c.reason,
                "tail": c.tail,
            }
            for c in checks
        ],
        "invariants": [
            {
                "kind": i.invariant.kind,
                "passed": i.passed,
                "unverifiable": i.unverifiable,
                "event_index": i.event_index,
                "reason": i.reason,
            }
            for i in invariants
        ],
        "passed": all(c.passed for c in checks) and all(i.passed for i in invariants),
    }


def run_matrix(cfg: Config, adapter: Adapter, base: Path, out: Path, jobs: int = 4) -> RunSummary:
    """Run every (side, task, run) not already stored under `out`, at most `jobs` at a time.

    `base` is the directory that relative `workdir` and `overlay` paths resolve against (the
    config file's directory). Raises BudgetExceeded after the pool drains if the cap was passed.
    """
    if jobs < 1:
        raise ValueError(f"jobs must be >= 1, got {jobs}")
    for task in cfg.tasks:
        plain_name(task.id, "task id")
    workdir = base / cfg.project.workdir
    if not workdir.is_dir():
        raise FileNotFoundError(f"project.workdir is not a directory: {workdir}")
    overlays = {side: base / v.overlay for side, v in cfg.variants.items()}
    for side, path in overlays.items():
        if not path.is_dir():
            raise FileNotFoundError(f"variant.{side}.overlay is not a directory: {path}")

    budget = _Budget(cfg.matrix.max_budget_usd)
    counts = {"written": 0, "skipped": 0, "errors": 0}
    lock = threading.Lock()

    sides = {"baseline": cfg.matrix.baseline, "candidate": cfg.matrix.candidate}

    def job(side: str, task: Task, n: int) -> None:
        path = out / side / task.id / f"{n}.json"
        variant = cfg.variants.get(side)
        overlay = variant.overlay if variant else None
        fp = fingerprint(sides[side], task, overlay, type(adapter).__name__)
        if _completed(path, fp):
            with lock:
                counts["skipped"] += 1
            return
        if budget.exceeded:
            return
        model = sides[side].model
        result = _run_one(task, side, n, model, fp, adapter, workdir, overlays.get(side), budget)
        _write_atomic(path, result)
        with lock:
            counts["written"] += 1
            counts["errors"] += result["status"] == "error"

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [
            pool.submit(job, side, task, n)
            for side in SIDES
            for task in cfg.tasks
            for n in range(cfg.matrix.runs)
        ]
    for future in futures:
        future.result()  # re-raise a write failure; adapter errors were already stored
    if budget.exceeded:
        raise BudgetExceeded(
            f"{budget.spent:g} USD spent, budget {budget.limit:g} USD; rerun with the same id "
            "to resume after raising matrix.max_budget_usd"
        )
    return RunSummary(**counts)
