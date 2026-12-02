# Verdict and exit codes

`churnbench compare BASELINE_DIR CANDIDATE_DIR` recomputes the upgrade verdict from stored results.
It reads only files on disk, so it works offline. Each directory holds `<task>/<n>.json` result
files, the layout `churnbench run` writes under `runs/<id>/<side>/`:

```
uv run churnbench compare runs/ledger-demo/baseline runs/ledger-demo/candidate
```

The two directories may come from different runs, for example last week's baseline against
today's candidate.

## Exit codes

| Code | Verdict | Meaning |
|---|---|---|
| 0 | PASS | No task regressed and every task had enough runs. |
| 1 | REGRESSION | At least one task regressed. |
| 2 | INCONCLUSIVE | No task regressed, but at least one task cannot be decided yet. |
| 3 | ERROR | Usage error, bad threshold, or a run directory that is missing, empty or holds a file that is not a run result. |

Usage errors exit 3, not argparse's usual 2, so a typo in a CI gate never reads as INCONCLUSIVE.

## Rule table

Each task is decided on its own, first matching row wins:

| # | Condition | Task verdict | Reason |
|---|---|---|---|
| 1 | An invariant fails in at least one candidate run and in no baseline run | REGRESSION | `invariant_violated` |
| 2 | Either side has fewer than `min_runs` ok results | INCONCLUSIVE | `too_few_runs` |
| 3 | Drop >= `min_drop` and Holm-adjusted p < `alpha` | REGRESSION | `pass_rate_drop` |
| 4 | Drop >= `min_drop` and Holm-adjusted p >= `alpha` | INCONCLUSIVE | `drop_not_significant` |
| 5 | Anything else | PASS | |

- **Invariants** are zero tolerance (`docs/invariants.md`), so row 1 needs no minimum number of
  runs. An invariant is matched by its position and kind in the task's invariant list.
- **Drop** is the baseline pass rate minus the candidate pass rate, computed as exact fractions:
  10/10 against 8/10 is a drop of exactly 0.2 and counts at `min_drop = 0.2`.
- **p** is the one-sided Fisher exact test that the baseline passes more often than the candidate,
  Holm-adjusted across all tasks in the comparison (`churnbench.stats`). It must be strictly
  below `alpha`.
- **Error results** (`status: "error"`, an adapter or sandbox failure) are not runs. They are
  counted and printed but never scored, so many errors push a task into `too_few_runs`.
- A task present on only one side has zero runs on the other and is `too_few_runs`.

The run verdict is REGRESSION if any task is REGRESSION, otherwise INCONCLUSIVE if any task is
INCONCLUSIVE, otherwise PASS.

Not yet in the rule, all planned for the "Inconclusive UX" item of a later release:

- a flaky-baseline check;
- an interval-width check (INCONCLUSIVE when the Wilson intervals are too wide to rule out a drop
  of `min_drop`). Until it lands, a small drop on few runs is PASS: 10/10 against 9/10 is PASS at
  the defaults, although the 95% Wilson interval for 9/10 (about 0.60 to 0.98) cannot exclude a
  0.2 drop. Raise `--min-runs` if that matters for your gate. A plain Wilson rule would also make
  10/10 against 10/10 INCONCLUSIVE below about 16 runs per side, which is why it is not in yet;
- a "runs needed" hint for INCONCLUSIVE.

## Thresholds

Defaults match the `[verdict]` table of `churnbench.toml`. Override them per call:

| Flag | Default | Range |
|---|---|---|
| `--alpha` | 0.05 | > 0 and <= 1 |
| `--min-drop` | 0.2 | > 0 and <= 1 |
| `--min-runs` | 5 | >= 1 |

These are defaults, not truths. The output prints the thresholds it used on its first line and
ends with `VERDICT: <VERDICT> (exit <code>)`.
