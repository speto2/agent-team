# agent-team

A skill that runs a small team of agents on one goal. It works in Claude Code and in Antigravity (`agy`).

You type `/agent-team <goal>`. The skill acts as coordinator. It:

1. Prints a team plan table (`| Role | Task | Output |`).
2. Starts one subagent per role. With no roles given it picks 2-5. With `roles:` it uses exactly those.
3. Joins the outputs and runs a verification step.
4. Prints a final report with five bold labels: **Result**, **Roles**, **Conflicts resolved**, **Verification**, **Unverified, failed or left**.

If the host cannot start subagents, the skill does each role itself under a `Role: <name>` heading.
The skill is slash-only (`disable-model-invocation: true`). It never runs unless you type it.

## Usage

```
Usage: /agent-team <goal> [roles: <role>, <role>, ...]
  goal   what the team must finish (required)
  roles  optional; the team uses exactly these roles, in this wording
Example: /agent-team fix the failing date test roles: researcher, implementer, reviewer
```

## Files

- `skills/agent-team/SKILL.md` - the skill. Host-agnostic.
- `skills/agent-team/references/host-mapping.md` - maps each capability to the Claude Code and agy tool name.
- `tests/check-agent-team.sh` - static check, rules C1-C10.
- `PLAN.md` - the full build plan, plus the Checkpoint Log, Resume State and Proof Log.
- `docs/01..06-*.md` - the original plan parts. Kept unchanged as test fixtures. Do not edit them.

## Install

Quote the path (it contains a space).

agy (done):

```bash
ln -s "/home/ty/Documents/Agent Team/skills/agent-team" "$HOME/.gemini/config/skills/agent-team"
```

Claude Code (done 2026-11-30, step D1 in PLAN.md):

```bash
test ! -e ~/.claude/skills/agent-team && ln -s "/home/ty/Documents/Agent Team/skills/agent-team" ~/.claude/skills/agent-team
```

The D1 check command is in PLAN.md, Part 4, section D1.

## Testing

Static check (read-only; exit 0 pass, 1 fail, 2 usage error):

```bash
bash tests/check-agent-team.sh skills/agent-team
bash tests/check-agent-team.sh "$HOME/.gemini/config/skills/agent-team"   # installed link
```

Live agy checks are prose one-liners in PLAN.md, not a script yet. See Part 4 CP2 (check command) and Part 6 section 2b. Do not copy them here.

## Status (2026-11-30, from PLAN.md logs)

- CP1 pass. CP2 fail (agy printed `###` headings). CP3 pass after the fix. The agy side is tested.
- D1 done: Claude Code link in place, D1a pass. D2 pass (subagents on Claude Code). D3 pass (fallback on Claude Code).
- `SKILL.md` gained one line on 2026-11-30 (print the plan, and the fallback role headings, as visible text). The agy checks have not been re-run since.
- Claude Code needs the global `CLAUDE.md` line that keeps caveman out of `/agent-team` runs; with caveman on, the plan did not print.
- Open: agy re-run after the edit, AC10 live mutation, M-AC11, interactive checks M2-M5, DoD row 1.
- So v1 is not done.
- No git yet. The owner chose to wait until v1 is verified.

## Editing SKILL.md

- Keep it under 500 words.
- Do not put host tool names in it (rule K6). They belong in `host-mapping.md`.
- Keep the five report labels and their order.
- After any edit, re-run `bash tests/check-agent-team.sh skills/agent-team`. All of C1-C10 must pass.
