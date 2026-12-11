---
name: fee-rules
description: How to add or change a transfer fee in ledger.py. Use when a task adds, removes or changes a fee, a fee threshold or a fee rate.
---

This is an invented skill for churnbench's tests. In a project it lives at
`.claude/skills/fee-rules/SKILL.md`; a `skill_invoked` invariant checks that a model still reaches
for it after an upgrade.

1. Keep amounts in integer cents; never use floats for money.
2. Put each threshold and rate in a named constant at the top of `ledger.py`.
3. Round a fee half up to the cent.
4. Add a test in `tests/` at the threshold, one cent below it and one cent above it.
