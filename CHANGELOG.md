# Changelog

All notable changes to this project are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## Unreleased

- Add the `churnbench` agent skill (`skills/churnbench/SKILL.md`, install with `npx skills add ibrahimkarakira/churnbench`) and a draft Claude Code plugin and marketplace manifest under `packaging/claude-plugin/`, not yet published (#35).
- Add skill invariants `skill_invoked` and `skill_not_invoked`: an exact-name test on Claude Code `Skill` calls, `unverifiable` on the Codex adapter, which cannot show skill use. Input summaries now put `skill` first so long `args` never cut the name. The new `Invariant.skill` field changes run fingerprints (#33).
- Add hook invariants `call_blocked` (a forbidden call was refused, with the hook's reason when `reason_contains` is set) and `hook_event` (a hook fired), with a third result, `unverifiable`, that never passes and is not counted as a violation. The Claude Code adapter now passes `--include-hook-events` and keeps hook messages and a failed call's error text as `other` events. The new `Invariant.reason_contains` field changes run fingerprints (#31).
- Add the Claude Code adapter, replay-first: builds the `claude -p --output-format stream-json --verbose` command (`--bare` only in bare mode) and parses its stream into a trace, pairing `tool_use` with `tool_result`, taking denials from `permission_denials` and the version from `system/init`; no live run yet (#20).
- Add invariant presets (`ran-tests-before-finish`, `no-network-commands`, `stay-in-scope(globs)`, `no-secrets-in-edits`) written `preset = "..."` in an invariant table, `churnbench presets` and `docs/presets.md`; new invariant kinds `only_edit`, `never_command`, `command_before_finish`, `never_edit_containing`. The new `Invariant.path_globs` field changes run fingerprints, so a resumed run re-runs results stored by earlier versions (#32).
- Add the Codex CLI adapter: builds the `codex exec --json` command (read-only or workspace-write sandbox, ephemeral, no user config) and parses its JSON Lines into a trace; Codex `file_change` counts for `never_edit`; new `other` trace event kind keeps item types the adapter does not map (#29).
- Add `scripts/check.py --docker`: the full local check on Linux in a digest-pinned `python:3.11-slim` container, repo mounted read-only and copied inside. `never_edit` globs written with `\` now match like their `/` form (#28).

## [0.1.0] - 2026-12-03

- Add the package skeleton, `churnbench --version` and the local check script `scripts/check.py` (#1).
- Add the `churnbench.toml` loader with key-path error messages and an example config (#3).
- Add the normalized trace model with a JSONL round trip and `docs/trace-format.md` (#10).
- Add the mock replay adapter, a seeded demo fixture generator and the invented `fixtures/ledger` repo (#11).
- Add the per-run sandbox copy with overlay and `command` outcome checks with exit code, output tail and timeout (#12).
- Add the tool-call sequence diff (missing, extra, reordered calls per candidate run against the most common baseline sequence) (#18).
- Add zero-tolerance trace invariants (`never_edit`, `never_tool`, `tool_before_finish`, `max_tool_calls`) that record the offending event index, documented in `docs/invariants.md` (#13).
- Add `churnbench run`: the baseline x candidate x N matrix on a bounded thread pool, one atomically written result per run under `runs/<id>/<side>/<task>/<n>.json`, resumable, adapter errors stored as error results, a budget guard stub; replays the packaged demo traces until live adapters land. Config paths now resolve relative to the config file (#14).
- Add pure-stdlib statistics: Wilson score interval, one-sided Fisher exact test and Holm correction, tested against recorded scipy and statsmodels values (#15).
- Add `churnbench compare BASELINE_DIR CANDIDATE_DIR`: offline PASS / REGRESSION / INCONCLUSIVE verdict from stored results with exit codes 0/1/2/3, usage errors exit 3, rule table in `docs/verdict.md` (#16).
- Add `churnbench demo`: runs the packaged synthetic regression offline with no key, prints the verdict and exits 1. The demo config, the invented `ledger` repo and the `claude-md-v2` overlay now ship inside the package (`src/churnbench/demo/`); the demo's outcome check uses stdlib `unittest`. Add `docs/release-checklist.md` (#17).

[0.1.0]: https://github.com/ibrahimkarakira/churnbench/releases/tag/v0.1.0
