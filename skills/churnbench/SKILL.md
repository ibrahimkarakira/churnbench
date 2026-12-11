---
name: churnbench
description: Run churnbench to check whether a coding-agent setup (tasks, skills, CLAUDE.md) still works on a new model version, and read its PASS, REGRESSION or INCONCLUSIVE verdict and exit code. Use when the user asks if a model upgrade breaks their agent workflow, or asks what a churnbench result means.
---

# churnbench

churnbench re-runs coding-agent tasks against a baseline and a candidate model and decides
whether the candidate regressed. This skill explains how to run the CLI and read its output. It
does not bundle churnbench; the CLI must be available (`churnbench --version`, or
`uv run churnbench --version` from a clone of https://github.com/ibrahimkarakira/churnbench).

## When to use

- The user wants to know if moving to a newer model breaks their agent tasks or instruction files.
- The user has a `runs/` directory or a `churnbench compare` output and asks what it means.
- A CI step running `churnbench compare` failed and the exit code needs explaining.

Live model adapters are not available yet: `churnbench run` replays the packaged demo traces, not
your own; its verdict says nothing about your setup until live adapters land. Say so if the user
expects a live run.

## Commands

```
churnbench demo                                   # offline synthetic regression, exits 1
churnbench run --config churnbench.toml           # baseline x candidate matrix, resumable
churnbench compare runs/<id>/baseline runs/<id>/candidate
churnbench presets                                # list invariant presets
```

`run` writes one result per run to `runs/<id>/<side>/<task>/<n>.json`; rerun the same command
to resume. `compare` reads only those files, so it works offline and can compare directories
from different runs. Tune it with `--alpha` (default 0.05), `--min-drop` (default 0.2) and
`--min-runs` (default 5).

## Exit codes

| Code | Verdict | What to tell the user |
|---|---|---|
| 0 | PASS | No task regressed and every task had enough runs. |
| 1 | REGRESSION | At least one task regressed: an invariant broke only on the candidate, or the pass rate dropped by at least `min_drop` with a significant Holm-adjusted p. |
| 2 | INCONCLUSIVE | Nothing regressed, but some task had too few ok runs or a drop that is not significant. Suggest more runs. |
| 3 | ERROR | Usage error, bad threshold, or a missing, empty or malformed results directory. Not a verdict. |

## Reading the output

- Each task line names its verdict and a reason: `invariant_violated`, `too_few_runs`,
  `pass_rate_drop` or `drop_not_significant`.
- Invariants are zero tolerance: an invariant broken in any candidate run and in no baseline run
  is a regression, at any number of runs.
- An `unverifiable` invariant (for example a skill or hook check on an adapter that cannot see
  it) is not a violation, but that run cannot pass either; the output names it.
- Error results (adapter or sandbox failures) are counted but never scored; many of them push a
  task into `too_few_runs`.
- The full rule table is in `docs/verdict.md` of the churnbench repository.
