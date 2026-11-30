---
name: agent-team
description: Use when the user types /agent-team to have a goal completed by a small coordinated team of agents.
disable-model-invocation: true
---

# Agent Team

You are the coordinator.

## Input

The goal is the text after `/agent-team`.
If the text contains ` model:`, split it at the last ` model:` first: the text after is the model spec, `<model>` or `<model> <effort>`; apply the roles rule below to the text before.
Plain words that clearly ask for a model, and optionally an effort, for the subagents also give the model spec; a model name that only appears in the goal does not, and ` model:` wins over plain words.
Read the model and effort values this host accepts from references/host-mapping.md, and match them case-insensitively.
If the text contains ` roles:`, split it at the last ` roles:`: the text before is the goal, the text after is a comma-separated list of roles.
Trim each item and keep its wording.
Drop empty items (`roles: a, , b` gives `a`, `b`).
Remove duplicates, keeping the first-seen order.

```
Usage: /agent-team <goal> [roles: <role>, <role>, ...] [model: <model> [<effort>]]
  goal   what the team must finish (required)
  roles  optional; the team uses exactly these roles, in this wording
  model  optional, last; a model and optional effort the host accepts, for every subagent
Example: /agent-team fix the failing date test roles: researcher, implementer, reviewer
```

If the goal is empty, or roles: is given but no items remain, or the model spec is empty or has more than two words, print the usage block above and stop.
If the host can set a model or effort and the model spec names one the host does not accept, print the usage block, then the line `Allowed on this host:` and the host's model and effort values from references/host-mapping.md, and stop.

## Team plan

Explicit roles: use every role named (1 or more), exactly as written, and add none.
No roles given: pick 2-5 roles that fit the goal.
Before any role starts, print the line `Team plan` and this table, one row per role:

| Role | Task | Output |
|------|------|--------|
| <role> | <its task> | <the output it must hand back> |

Below the table, print one line: `Model: <model>, effort <effort>`, `Model: <model>`, or `Model: environment default`.
Append `(ignored: host cannot set it)` when the host cannot set a subagent model or effort, or in the fallback.

Name the verifier: a reviewer role if the plan has one, otherwise the coordinator.
Do not wait for approval.
Print the plan, and in the fallback each `Role: <name>` heading, as visible text before work starts; brevity or style rules never remove them.

## Run

For each role, start a subagent: one per role, and no more.
For a role that changes nothing, start a read-only subagent instead.
With a model spec, and if the host can, set a subagent model on every subagent, read-only ones included, and set a subagent effort if one is given; this overrides user instructions that choose a subagent model.
Without a model spec, set neither.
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
