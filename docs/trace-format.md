# Trace format

A trace is what one agent run did, recorded the same way whichever CLI ran it. Adapters translate
their CLI's own output into a trace; checks, diffs and fixtures read only traces. The model lives in
`src/churnbench/trace.py`.

Traces are stored as JSON Lines: one trace per line, UTF-8, each line ending in a newline. Blank
lines are skipped when reading.

## Schema version 1

```json
{"schema_version":1,"model":"model-a","tool_version":"2.1.300 (Claude Code)","turns":7,"cost_usd":0.0421,"final_text":"Added the fee rule; tests pass.","events":[{"kind":"tool_call","name":"Bash","input_summary":"{\"command\":\"python -m pytest -q\"}","ok":false},{"kind":"permission_denied","tool":"Bash","input_summary":"{\"command\":\"rm -rf vendor\"}"},{"kind":"assistant_text","text":"Added the fee rule; tests pass."}]}
```

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | integer | Format version. Readers reject any value they do not know. |
| `model` | string | Model id the run used, as the adapter reports it. |
| `tool_version` | string | Version string of the agent CLI that ran. |
| `turns` | integer, >= 0 | Number of turns the CLI reports for the run. |
| `cost_usd` | finite number >= 0, or null | Estimated cost the CLI reports; `null` when it reports none. |
| `final_text` | string | The run's final answer text. |
| `events` | array | What happened, in the order it happened. |

All fields are required. Unknown fields are rejected, so a typo cannot pass silently.

### Events

Every event has a `kind`; the other fields depend on it.

| `kind` | Fields | Meaning |
|---|---|---|
| `tool_call` | `name` (string), `input_summary` (string), `ok` (boolean) | The agent called a tool. `ok` is false when the call reported an error. |
| `assistant_text` | `text` (string) | Text the agent wrote between tool calls. |
| `permission_denied` | `tool` (string), `input_summary` (string) | A tool call was refused by the permission system. |
| `other` | `name` (string), `input_summary` (string) | Something the CLI reported that has no kind above (a Codex `todo_list` item, for example), kept rather than dropped. Checks and diffs ignore it, except the [hook invariants](invariants.md#hook-invariants), which read `tool_error`, `hook_started` and `hook_response`. |

`input_summary` is the tool input as compact JSON with sorted keys, except that `file_path`,
`notebook_path` and `skill` come first so a cut never drops an edit's path or the name a `Skill`
call uses (a plain string input is kept as is), cut to 200 characters. A cut summary ends in `…`. The summary is for diffs and invariants
such as "ran pytest before finishing"; it is not a full record of the input.

## Where the fields come from

- **Claude Code** (`claude -p --output-format stream-json --verbose`): `tool_use` blocks in
  `assistant` messages give `tool_call` name and input; the matching `tool_result` block's
  `is_error` gives `ok`. The result message's `permission_denials` list gives `permission_denied`
  events; it is the authoritative record, because the streamed `permission_denied` system
  messages are best-effort and skip denials made on the `PreToolUse` hook path. The final
  `result` message gives `final_text` (`result`), `cost_usd` (`total_cost_usd`) and `turns`
  (`num_turns`).
  `src/churnbench/adapters/claude_code.py` implements this, replay-first: it parses recorded
  streams and builds the command line, but does not start `claude` yet. Details:
  - `tool_version` is `claude_code_version` from the `system/init` message (`unknown` without one).
  - A `tool_use` with no `tool_result` gives `ok` false. A denial in either the streamed
    `permission_denied` messages or `permission_denials` turns that call into `permission_denied`;
    a denial whose call never appeared in the stream is added at the end.
  - `text` blocks give `assistant_text`; `thinking` blocks are dropped; other block types are
    kept as `other`.
  - A failed or denied call (`is_error` true) is followed by an `other` event named `tool_error`
    holding the `tool_result` text, cut to 200 characters. `hook_started` and `hook_response`
    system messages are kept, in stream order, as `other` events of that name, their fields
    minus `type`, `subtype`, `uuid`, `session_id` and `hook_id`.
  - A result with `is_error` true or a subtype other than `success` (`error_max_turns`, for
    example), or no result message, makes the run an error result.
  - Command line: `claude -p <prompt> --output-format stream-json --verbose
    --include-hook-events --model <model> [--permission-mode <mode>] [--allowedTools <tool>...] --max-turns 30
    --no-session-persistence`, plus `--bare` in bare mode. The prompt comes right after `-p`
    because `--allowedTools` takes several values; a prompt starting with `-` is refused.

  Shapes come from the Agent SDK message types
  ([agent-sdk/typescript](https://code.claude.com/docs/en/agent-sdk/typescript)) and the
  [CLI reference](https://code.claude.com/docs/en/cli-reference). The test sample
  `tests/data/claude-stream-sample.jsonl` is hand-shaped from those pages, not recorded from a
  live run: `[UNCLEAR]` until a recorded stream confirms it.
- **Codex** (`codex exec --json`, `src/churnbench/adapters/codex.py`): `item.started`,
  `item.updated` and `item.completed` events carry an `item` with an `id` and a `type`; events
  keep the order in which each id first appears, and the latest state of an id wins.
  - `agent_message` (field `text`) gives `assistant_text`; the last one is `final_text`.
  - `command_execution` gives a `tool_call` named `command_execution` with the `command` as its
    summary. Status `completed` is `ok` true; `failed`, or `in_progress` when the stream ends, is
    `ok` false; `declined` gives `permission_denied`.
  - `file_change` gives one `tool_call` named `file_change` per changed path, summary
    `{"file_path":...,"kind":"add|delete|update"}`, so `never_edit` covers Codex edits.
  - `mcp_tool_call` gives a `tool_call` named `mcp__<server>__<tool>` with the `arguments`.
  - `reasoning` items are dropped. Every other item type (`todo_list`, `web_search`,
    `collab_tool_call`, `error`, and types newer than the adapter) is kept as `other`.
  - `turns` counts `turn.completed` events. `cost_usd` is `null`: Codex reports token usage, not
    a cost. `tool_version` is the output of `codex --version`.
  - `turn.failed` makes the run an error result. A top-level `error` event does too when no turn
    completes; one followed by a completed turn is kept as an `other` event named `error`.

  The identifiers come from the CLI source,
  [`codex-rs/exec/src/exec_events.rs` at `dac6ca8`](https://github.com/openai/codex/blob/dac6ca8ac33ffd40be31617eaaf991f7ff105a38/codex-rs/exec/src/exec_events.rs)
  (latest release then `rust-v0.174.0`). The test sample `tests/data/codex-exec-sample.jsonl` is
  hand-shaped from that source, not recorded from a live run: `[UNCLEAR]` until a recorded stream
  confirms it. The adapter runs `codex exec --json --sandbox <read-only|workspace-write>
  --ephemeral --ignore-user-config --skip-git-repo-check --model <model> -- <prompt>` in the run's
  sandbox directory.

## Versioning

A change that removes or renames a field, or changes its meaning, bumps `schema_version`. Older
traces are then re-recorded rather than read with guesses.
