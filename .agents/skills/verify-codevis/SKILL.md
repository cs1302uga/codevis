---
name: verify-codevis
description: Verify a Codevis plan, workflow, hook or package change and report which acceptance checks actually ran.
---

# Verify Codevis

1. Read [AGENTS.md](../../../AGENTS.md). Check the current branch, diff,
   untracked files and the affected milestone in the plan.
2. Run the documented lint and test commands. Include new files in a
   disposable checkout or index if the real index does not track them.
   Do not stage a contributor's work to make a check pass.
3. For workflow changes, run actionlint and the label dry run. For hook
   changes, exercise a valid subject, an invalid subject and a valid
   subject with a forbidden footer using temporary messages.
4. For package changes, use the isolated environments and consumer checks
   in M2 through M8 as they become available. Use the trace, render and
   reuse decisions to choose a positive case and a regression case.
5. Report revision or working tree, commands, outcomes, skips and missing
   dependencies. Separate automated checks, actual guest runs, visual
   approval and hosted results. Never infer success from a skipped run.
