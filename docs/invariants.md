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
