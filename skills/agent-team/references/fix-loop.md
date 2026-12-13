# Fix loop

Read this file only when verification or review finds a failure.

A failure is a check that fails now but passed or did not exist in the baseline, a warning count above its baseline, or a reviewer finding that the result misses the goal or a role's task. A check that already failed in the baseline is not a failure; report it under **Verification**.

While failures remain, run a round:

1. `message a subagent` for each role whose work caused a failure: send it the exact failing output, the command and its failing lines unchanged, and ask it to fix only that. Wait for its reply.
2. Rerun the checks.
3. If the plan has a reviewer role, message it once to review the new changes against the goal and the tasks.

Rules:
- One round is one message sent back to a role, so `rounds: 0` means the role was never sent back; each role gets at most 3 rounds.
- Never start a new subagent for a fix; only if messaging a subagent fails, start that role's subagent again with its brief and the failing output.
- Stop when every check and the reviewer pass, or when no role with a failure has rounds left.
- In the fallback, redo the role's work yourself; each redo is one round.
