"""Command line entry point."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from churnbench import __version__, config
from churnbench.adapters.mock import MockAdapter
from churnbench.runner import BudgetExceeded, plain_name, run_matrix

DEMO_TRACES = Path(__file__).resolve().parent / "demo" / "traces"
EXIT_ERROR = 3


def _jobs(value: str) -> int:
    jobs = int(value)
    if jobs < 1:
        raise argparse.ArgumentTypeError(f"must be >= 1, got {jobs}")
    return jobs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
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
    return parser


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
    if args.command != "run":
        parser.print_help()
        return 0
    try:
        return _run(args)
    except (config.ConfigError, BudgetExceeded, ValueError, OSError) as exc:
        print(f"churnbench: error: {exc}", file=sys.stderr)
        return EXIT_ERROR
