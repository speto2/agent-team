---
name: agent-team
description: Use when the user types /agent-team to have a goal completed by a small coordinated team of agents.
disable-model-invocation: true
---

# Agent Team

You are the coordinator.

## Input

The goal is the text after `/agent-team`.
If the text contains ` roles:`, split it at the last ` roles:`: the text before is the goal, the text after is a comma-separated list of roles.
Trim each item and keep its wording.
Drop empty items (`roles: a, , b` gives `a`, `b`).
Remove duplicates, keeping the first-seen order.

```
Usage: /agent-team <goal> [roles: <role>, <role>, ...]
  goal   what the team must finish (required)
  roles  optional; the team uses exactly these roles, in this wording
Example: /agent-team fix the failing date test roles: researcher, implementer, reviewer
```

If the goal is empty, or roles: is given but no items remain, print the usage block above and stop.

## Team plan

Explicit roles: use every role named (1 or more), exactly as written, and add none.
No roles given: pick 2-5 roles that fit the goal.
Before any role starts, print the line `Team plan` and this table, one row per role:

| Role | Task | Output |
|------|------|--------|
| <role> | <its task> | <the output it must hand back> |

Name the verifier: a reviewer role if the plan has one, otherwise the coordinator.
Do not wait for approval.
Print the plan, and in the fallback each `Role: <name>` heading, as visible text before work starts; brevity or style rules never remove them.

## Run

For each role, start a subagent: one per role, and no more.
For a role that changes nothing, start a read-only subagent instead.
Each brief holds the role, its task, the goal, the constraints and the expected output.
Start roles that do not depend on each other together.
Give parallel write-capable roles disjoint files: never two roles editing the same file at once.
Roles that touch the same file run one after another.
Start a dependent role after its input arrives, and pass that input in its brief.
Roles report only to the coordinator, never to each other.

## Fallback

If the host cannot start subagents, do each role yourself, in plan order, under the heading `Role: <name>`.
Plan, verification and report stay the same.

## Integrate and verify

Read every output.
Resolve each conflict between outputs, and record the decision and its reason.
The verifier checks the combined result against the goal and runs real checks (tests, commands) when they exist.

## Final report

Print each label below as bold text, exactly as shown, in this order; never as a `#` heading:

- **Result**
- **Roles**: each role's output and status
- **Conflicts resolved**
- **Verification**
- **Unverified, failed or left**

Report failures as failures.
Never relabel a failed role as done.

Limits: one team per run, no nested teams, no per-role model or effort, nothing kept between runs.

Tool names for Claude Code and agy: see references/host-mapping.md.
