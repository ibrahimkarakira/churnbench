# Release checklist

Copy the "Before the PR" list into the release PR and tick each line only with its evidence in the
PR body. There is no release workflow and no CI: every step runs on the maintainer's machine.

Versions follow Semantic Versioning (0.y.z while the project is in initial development); the
changelog follows Keep a Changelog 1.1.0.

## Before the PR

- [ ] `pyproject.toml` and `src/churnbench/__init__.py` carry the new version, and `uv lock` has
      updated `uv.lock` (`tests/test_cli.py` fails when the version and the changelog disagree).
      The plugin's `plugin.json` carries it too
      (`tests/test_packaging.py` fails otherwise).
- [ ] Only in the release that publishes the Claude Code plugin: move (not copy)
      the draft to the repo root with `git mv packaging/claude-plugin/.claude-plugin .claude-plugin`,
      so there is one manifest copy and `tests/test_packaging.py` checks it there; add the
      `/plugin marketplace add ibrahimkarakira/churnbench` install line to the README, and in
      `tests/test_packaging.py` delete `test_no_marketplace_at_repo_root` and the
      `"plugin marketplace add"` assertion in `test_readme_has_skills_line_only`. Both fail on
      purpose until then.
- [ ] `CHANGELOG.md`: the `Unreleased` entries are moved under `## [x.y.z] - YYYY-MM-DD`,
      `Unreleased` stays empty above it, and a `[x.y.z]:` link points at the release tag.
- [ ] Release notes in `docs/releases/vx.y.z.md`: what is in it, how to try it, what is not in it.
- [ ] `uv run scripts/check.py` exits 0 (lint, tests, `uv build`) on Windows, and
      `uv run scripts/check.py --docker` exits 0 on Linux.
- [ ] The wheel in `dist/` lists the demo data (`churnbench/demo/churnbench.toml`, `ledger/`,
      `variants/`, `traces/`).
- [ ] From a clean venv outside the clone: `pip install dist/churnbench-x.y.z-py3-none-any.whl`,
      then `churnbench --version` prints the new version and `churnbench demo` prints a
      `REGRESSION` verdict and exits 1. Paste the transcript.
- [ ] Every claim in the release notes is backed by a command output or a source; anything else
      is marked `[UNCLEAR]` or removed.

## After the PR

1. If merging on a later day than the changelog date, update the date in `CHANGELOG.md` on the
   PR branch and push.
2. Merge the PR (rebase).
3. Tag and push: `git switch main && git pull --ff-only && git tag -a vx.y.z -m "vx.y.z" && git push origin vx.y.z`.
4. Create the GitHub Release from that tag, so `gh` does not create a tag of its own:
   `gh release create vx.y.z --verify-tag --title "vx.y.z" --notes-file docs/releases/vx.y.z.md`.
5. PyPI, by Ibrahim on his machine only: from the tagged commit, `uv build` then `uv publish`
   with a PyPI API token scoped to `churnbench` (`--token` or `UV_PUBLISH_TOKEN`; see
   https://docs.astral.sh/uv/guides/package/ and https://pypi.org/help/#apitoken). Never commit
   or log the token. Until this step is done, PyPI is pending and the install line is the wheel
   from the GitHub Release.
