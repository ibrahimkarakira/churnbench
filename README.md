# churnbench

Will your agent setup survive the next model? churnbench aims to re-run your coding-agent tasks,
skills and instruction files against two model versions and give a pass or fail verdict on the
upgrade. That is the goal, not what it does today.

Status: early. `churnbench run` runs the baseline x candidate matrix, but it replays the packaged
demo traces (live adapters are not available yet). The quickest look, offline and with no key:

```
churnbench demo
```

It replays a synthetic regression (two placeholder models on an invented `ledger` repo), prints
the verdict and exits 1. The same run, step by step, from a clone:

```
uv run churnbench run --config src/churnbench/demo/churnbench.toml
uv run churnbench compare runs/ledger-demo/baseline runs/ledger-demo/candidate
```

Results land in `runs/<id>/<side>/<task>/<n>.json`; rerun the same command to resume. `compare`
prints the verdict and exits 0 pass, 1 regression, 2 inconclusive, 3 error
(`docs/verdict.md`).

## Agent skill

A skill that tells your coding agent how to run churnbench and read its verdict and exit codes
(`skills/churnbench/SKILL.md`; it does not bundle the CLI):

```
npx skills add ibrahimkarakira/churnbench
```

## Develop

Requires [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer.

```
uv run churnbench --version
uv run scripts/check.py
```

`scripts/check.py` runs lint, tests and the package build. There is no CI in this repository; the
check runs on the maintainer's machine before every push.

## License

Code: Apache-2.0 (`LICENSE`). Prose and docs: CC BY 4.0 (`LICENSE-docs`).
