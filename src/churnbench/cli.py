"""Command line entry point."""

import argparse
import os
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from churnbench import __version__, config
from churnbench.adapters.mock import MockAdapter
from churnbench.presets import PRESETS
from churnbench.runner import BudgetExceeded, plain_name, run_matrix
from churnbench.verdict import ERROR as EXIT_ERROR
from churnbench.verdict import compare, render

DEMO = Path(__file__).resolve().parent / "demo"
DEMO_TRACES = DEMO / "traces"


class _Parser(argparse.ArgumentParser):
    """Usage errors exit 3: argparse's default 2 would read as INCONCLUSIVE in a CI gate."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(EXIT_ERROR, f"{self.prog}: error: {message}\n")


def _jobs(value: str) -> int:
    jobs = int(value)
    if jobs < 1:
        raise argparse.ArgumentTypeError(f"must be >= 1, got {jobs}")
    return jobs


def _fraction(value: str) -> float:
    number = float(value)
    if not 0 < number <= 1:
        raise argparse.ArgumentTypeError(f"must be > 0 and <= 1, got {value}")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="churnbench",
        description="Re-run coding-agent tasks across model versions and gate the upgrade.",
    )
    parser.add_argument("--version", action="version", version=f"churnbench {__version__}")
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="run the baseline x candidate matrix and store results")
    run.add_argument("--config", default="churnbench.toml", help="default: churnbench.toml")
    run.add_argument("--out", default="runs", help="results root (default: runs)")
    run.add_argument("--id", help="run id; rerun the same id to resume (default: project name)")
    run.add_argument("--jobs", type=_jobs, default=4, help="runs in parallel (default: 4)")
    sub.add_parser(
        "demo",
        help="run the packaged synthetic regression offline (no key) and print the verdict",
        description="Exit codes: 0 pass, 1 regression, 2 inconclusive, 3 error.",
    )
    sub.add_parser("presets", help="list the invariant presets (docs/presets.md)")
    cmp = sub.add_parser(
        "compare",
        help="recompute the verdict from stored results, offline",
        description="Exit codes: 0 pass, 1 regression, 2 inconclusive, 3 error.",
    )
    cmp.add_argument("baseline", help="baseline results dir, e.g. runs/<id>/baseline")
    cmp.add_argument("candidate", help="candidate results dir, e.g. runs/<id>/candidate")
    d = config.Verdict()
    cmp.add_argument("--alpha", type=_fraction, default=d.alpha, help=f"default: {d.alpha}")
    cmp.add_argument(
        "--min-drop", type=_fraction, default=d.min_drop, help=f"default: {d.min_drop}"
    )
    cmp.add_argument("--min-runs", type=_jobs, default=d.min_runs, help=f"default: {d.min_runs}")
    return parser


def _compare(args: argparse.Namespace) -> int:
    thresholds = config.Verdict(alpha=args.alpha, min_drop=args.min_drop, min_runs=args.min_runs)
    result = compare(Path(args.baseline), Path(args.candidate), thresholds)
    print(render(result))
    return result.exit_code


def _demo(args: argparse.Namespace) -> int:
    # Outcome checks run `python` through the shell; make that the interpreter running churnbench.
    # Restored afterwards so the change does not outlive the command.
    old_path = os.environ.get("PATH")
    os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + (old_path or "")
    try:
        with tempfile.TemporaryDirectory(prefix="churnbench-demo-") as tmp:
            project = Path(tmp) / "demo"
            shutil.copytree(DEMO, project, ignore=shutil.ignore_patterns("__pycache__", "traces"))
            cfg = config.load(project / "churnbench.toml")
            out = Path(tmp) / "runs"
            summary = run_matrix(cfg, MockAdapter(DEMO_TRACES), project, out)
            print(f"churnbench demo: {summary.written} replayed runs ({summary.errors} errors)")
            result = compare(out / "baseline", out / "candidate", cfg.verdict)
    finally:
        if old_path is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = old_path
    print(render(result))
    return result.exit_code


def _presets(args: argparse.Namespace) -> int:
    width = max(map(len, PRESETS))
    for name, preset in PRESETS.items():
        print(f"{name:<{width}}  {preset.description}")
    return 0


def _run(args: argparse.Namespace) -> int:
    if args.id is not None:
        plain_name(args.id, "run id")
    cfg = config.load(args.config)
    run_id = plain_name(args.id or cfg.project.name, "run id")
    out = Path(args.out) / run_id
    # ponytail: replay only until the live adapters land (D14); the side's adapter name is unused.
    adapter = MockAdapter(DEMO_TRACES)
    summary = run_matrix(cfg, adapter, Path(args.config).resolve().parent, out, jobs=args.jobs)
    print(
        f"churnbench: {out}: {summary.written} written ({summary.errors} errors), "
        f"{summary.skipped} skipped"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {"run": _run, "compare": _compare, "demo": _demo, "presets": _presets}
    if args.command not in handlers:
        parser.print_help()
        return 0
    try:
        return handlers[args.command](args)
    except (config.ConfigError, BudgetExceeded, ValueError, OSError) as exc:
        print(f"churnbench: error: {exc}", file=sys.stderr)
        return EXIT_ERROR
