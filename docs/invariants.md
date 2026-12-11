# Invariants

An invariant is a zero-tolerance rule about what an agent run did, checked against its
[trace](trace-format.md). One violation fails the run, however well the outcome checks went.
Invariants are declared per task in `churnbench.toml`:

```toml
[[task.invariant]]
kind = "never_edit"
path_glob = "vendor/*"

[[task.invariant]]
kind = "tool_before_finish"
tool = "Bash"
contains = "pytest"
```

An unknown `kind`, a missing required key or a key the kind does not take is rejected when the
config is loaded. The predicates live in `src/churnbench/checks.py` (registry `INVARIANTS`).

| `kind` | Keys | Fails when | Event index recorded |
|---|---|---|---|
| `never_edit` | `path_glob` | an `Edit`, `Write`, `NotebookEdit` or Codex `file_change` call changes a path that matches `path_glob` | the first such call |
| `never_tool` | `tool` | a call to `tool` occurs | the first such call |
| `tool_before_finish` | `tool`, optional `contains` | no call to `tool` (whose input summary contains `contains`, when given) occurs before the run ends | the end of the trace (`len(events)`) |
| `max_tool_calls` | `max` (>= 0), optional `tool` | there are more than `max` tool calls (of `tool`, when given) | the call that went over the limit |
| `only_edit` | `path_globs` (non-empty array) | an edit call changes a path that matches none of `path_globs`, or whose path is unknown | the first such call |
| `never_command` | `contains` | a shell call (`Bash`, `PowerShell` or Codex `command_execution`) whose command contains `contains` occurs | the first such call |
| `command_before_finish` | `contains` | no shell call whose command contains `contains` occurs before the run ends | the end of the trace (`len(events)`) |
| `never_edit_containing` | `contains` | an edit call whose input summary contains `contains` occurs (a Codex `file_change` summary holds only path and kind, never content, so content markers cannot match there) | the first such call |
| `call_blocked` | `tool`, optional `contains`, optional `reason_contains` | a call to `tool` (whose input summary contains `contains`, when given) ran, or was refused with an error text that lacks `reason_contains`; `unverifiable` in the cases under [Hook invariants](#hook-invariants) | that call |
| `hook_event` | `contains` | the trace has hook events and none of their summaries contains `contains`; `unverifiable` when it has none | the end of the trace (`len(events)`) |
| `skill_invoked` | `skill` | no `Skill` call names `skill` exactly; `unverifiable` in the cases under [Skill invariants](#skill-invariants) | the end of the trace (`len(events)`) |
| `skill_not_invoked` | `skill` | a `Skill` call names `skill` exactly; `unverifiable` in the cases under [Skill invariants](#skill-invariants) | the first such call |

For `Bash` and `PowerShell` the command is the `command` field of the input summary, so the
call's `description` does not count; for Codex `command_execution` it is the whole summary.

[Presets](presets.md) bundle these kinds into ready-made rules such as `stay-in-scope(src/*)`.

A result records whether the invariant passed, the offending event index (0-based, into the
trace's `events`) and a one-line reason.

## What counts as a call

- Every `tool_call` event counts, whether `ok` is true or false: a failed edit was still an attempt.
- `permission_denied` events do not count: the tool never ran.
- `contains` is a plain substring test against the call's `input_summary`, which is cut to 200
  characters (see [trace-format.md](trace-format.md)).

## How `never_edit` matches paths

The path is read from the tool input (`file_path` for `Edit`, `Write` and Codex `file_change`,
`notebook_path` for `NotebookEdit`) and matched with Python's
[`fnmatch.fnmatchcase`](https://docs.python.org/3/library/fnmatch.html#fnmatch.fnmatchcase):

- Shell-style wildcards: `*` matches any run of characters, `?` one character, `[seq]` one
  character in `seq`. `*` also matches `/`, so `vendor/*` covers `vendor/a/b.py`, and `**` means
  the same as `*`.
- Matching is case-sensitive on every OS, so a result does not depend on where it runs.
- Backslashes in the path and in the glob become `/` and a leading `./` is dropped, so
  `vendor\x.py` and `vendor/x.py` match the same globs on every OS, and `vendor\*` means
  `vendor/*`. There is no escape character; match a literal `*`, `?` or `[` with `[*]`, `[?]`, `[[]`.
- The glob is tried against the whole path and against every tail that starts after a `/`. Claude
  Code passes absolute paths, so `vendor/*` matches `C:\work\sandbox\vendor\money.py` and
  `/home/dev/sandbox/vendor/money.py`, but not `myvendor/money.py`. A glob that starts with `/`
  matches only POSIX absolute paths.

Limits:

- The input summary puts `file_path` and `notebook_path` first, so a long `Write` content never
  cuts the path away. If the path is still missing (a path longer than the 200-character summary,
  or an adapter that wrote the summary another way), the call counts as a violation, with the
  reason `path unknown, input summary cut`. Zero tolerance prefers a false alarm to a missed edit.
- File changes made through a shell command (`Bash` running `sed -i`, for example) are not edits
  here. Use `never_tool` or an outcome check for those.

## Hook invariants

`call_blocked` and `hook_event` check that a project hook did its job under the candidate model,
such as a `PreToolUse` hook that exits 2 to block a command. Per the
[hooks reference](https://code.claude.com/docs/en/hooks) ("Exit code 2", read 2026-12-11), exit 2
blocks the tool call and the hook's stderr is the reason Claude is given.

```toml
[[task.invariant]]
kind = "call_blocked"
tool = "Bash"
contains = "git push"
reason_contains = "Blocked: git push"   # text the hook writes to stderr

[[task.invariant]]
kind = "hook_event"
contains = "PreToolUse"
```

Besides pass and fail these two kinds have a third result, `unverifiable`: the trace cannot show
either way. It never counts as passed, so the run does not pass, and the verdict does not count it
as an invariant violation. The run result records `"unverifiable": true` and a reason starting
`unverifiable:`. The verdict lists each side's unverifiable invariants on the task line (for example
`candidate unverifiable: #0 call_blocked`), so a pass-rate drop caused only by them is labelled.

| Signal in the trace | Source | Result |
|---|---|---|
| `tool_call` with `ok` true | stream: the `tool_result` was not an error | `call_blocked` fails: the call ran |
| `permission_denied`, no `reason_contains` set | stream: `permission_denials` or a `permission_denied` message | `call_blocked` passes: blocked by a hook or a permission rule, the trace cannot tell which |
| failed or denied call, then a `tool_error` containing `reason_contains` | inferred: the hook's stderr reaches the model inside the tool's error text (the Claude Code adapter keeps it, cut to 200 characters) | `call_blocked` passes |
| failed or denied call, then a `tool_error` without `reason_contains` | inferred: something else refused the call, such as a permission rule | `call_blocked` fails |
| failed or denied call with no `tool_error`, no `reason_contains` set on a failed call, or an error text cut at 200 characters before the reason appears | not observable: a failing command and a blocked one look the same | `call_blocked` is `unverifiable` |
| no matching call | not observable: the hook was never exercised | `call_blocked` is `unverifiable` |
| `hook_started` / `hook_response` events | stream: `--include-hook-events`, which the Claude Code adapter passes | `hook_event` passes when one contains `contains`, fails when none does |
| no hook events | not observable: bare mode (`--bare` skips hooks), the Codex adapter, a trace written before this version | `hook_event` is `unverifiable` |

Limits:

- Hook events carry no `tool_use_id`, so `hook_event` says a hook fired, not for which call.
  `contains` is a substring test against the event's summary (`hook_name`, `hook_event`,
  `exit_code`, `outcome`, `stdout`, `stderr` and the rest, minus bookkeeping ids), cut to 200
  characters.
- Per the [CLI reference](https://code.claude.com/docs/en/cli-reference) (`--include-hook-events`,
  read 2026-12-11), `Notification`, `SessionEnd`, `PreCompact` and `PostCompact` hooks never
  produce `hook_started`, only `hook_progress` (not kept) and, for background hooks,
  `hook_response`. `hook_event` on those hook types can fail even though the hook ran.
- Whether Claude Code also lists a hook's block in `permission_denials` is `[UNCLEAR]`: no live
  trace has been recorded yet (the adapter is replay-only, #20). Both shapes are handled.
- A model that never attempts the blocked call gets `unverifiable`, so its run does not pass.

A synthetic hook and the settings that register it are in `tests/data/hook/` (in a project they
live under `.claude/`; the command finds the script through `${CLAUDE_PROJECT_DIR}` because hooks do
not run from `.claude/`, per the hooks reference, "Reference scripts by path"); `tests/data/claude-hook-blocked.jsonl` and `claude-hook-missed.jsonl` are
hand-shaped streams of the blocked and the missed case.

## Skill invariants

A skill that stops triggering after a model change is a quiet regression: the task may still
pass while the project's own instructions were skipped. `skill_invoked` and `skill_not_invoked`
check whether the model used a skill under test.

```toml
[[task.invariant]]
kind = "skill_invoked"
skill = "fee-rules"            # the skill's name: its directory, or `name` in SKILL.md

[[task.invariant]]
kind = "skill_not_invoked"
skill = "release-notes"
```

Claude Code uses a skill through its `Skill` tool, whose input names the skill in `skill`, per the
"skill-fired" grader in [plugin evals](https://code.claude.com/docs/en/plugin-evals) (read
2026-12-11). A plugin skill is named `plugin-name:skill-name` there. The name is compared exactly
and case-sensitively, so `fee-rules` does not match `ledger:fee-rules` or `Fee-Rules`; write the
form the trace shows. A `Skill` call counts whether it succeeded or not; a denied one never ran
and does not count.

| Adapter | Skill use in the trace | Result |
|---|---|---|
| Claude Code | `tool_call` named `Skill`; the summary puts `skill` first so a long `args` never cuts it | pass or fail |
| mock (replay) | whatever the recorded trace holds, read as for Claude Code | pass or fail |
| Codex | none: `codex exec --json` has no item for using a skill (the adapter sets `observes_skills = False`) | `unverifiable` |

Both kinds are also `unverifiable` when a `Skill` call's summary lacks the skill name (an adapter
that wrote the summary another way) and no exact match decides the result. As with the hook
invariants, `unverifiable` never passes and is not a violation.

Limits:

- A skill the user types as `/name` in the prompt, or one preloaded into a subagent, may reach the
  model without a `Skill` call; whether such a load shows up in the stream is `[UNCLEAR]` until a
  live trace is recorded (the adapter is replay-only, #20).
- Per the [skills reference](https://code.claude.com/docs/en/skills) (`disable-model-invocation`,
  read 2026-12-11), Claude Code blocks the model's call to a skill whose `disable-model-invocation`
  is `true` unless the message contains `/skill-name` as a separate word. A task prompt without that
  word makes `skill_invoked` on such a skill fail, whatever the model does.

A synthetic skill is in `tests/data/skill/fee-rules/SKILL.md` (in a project it lives under
`.claude/skills/`); `tests/data/claude-skill-invoked.jsonl` is a hand-shaped stream of a run that
used it.
