"""Synthetic PreToolUse hook for the hook-invariant fixtures: blocks any Bash command that runs
`git push`. Exit 2 blocks the call and its stderr is the reason Claude sees
(https://code.claude.com/docs/en/hooks, "Exit code 2"). In a project it lives under `.claude/`,
registered by the `settings.json` next to it, which finds it through `${CLAUDE_PROJECT_DIR}`
because a hook does not run from `.claude/` (same page, "Reference scripts by path")."""

import json
import sys

command = json.load(sys.stdin).get("tool_input", {}).get("command", "")
if "git push" in command:
    print("Blocked: git push is not allowed in this repo", file=sys.stderr)
    sys.exit(2)
sys.exit(0)
