---
name: agent-team
description: Use when the user types /agent-team to have a goal completed by a small coordinated team of agents.
disable-model-invocation: true
---

# Agent Team

You are the coordinator.

## Input

The goal is the text after `/agent-team`.
If the text contains ` model:`, split it at the last ` model:` first: the text after is the model spec, `<model>` or `<model> <effort>`, and the text before is the goal, which the steps below work on in order.
Plain words that clearly ask all the subagents to use a model, and optionally an effort, also give the model spec, even when the model word is misspelled (close to a listed model name); plain words that ask for an effort but no model give a spec of that effort alone.
A model name that only appears in the goal does not give a model spec, and ` model:` wins over plain words: the plain-words spec, effort included, is dropped.
Before the roles split, remove that plain-words phrase wherever it appears, in the goal or the role list, even when ` model:` gives the spec; then check the spec below as for ` model:`.
Read the model and effort values from references/host-mapping.md; match every listed value case-insensitively, and pass and print each value as written there.
If the text contains ` roles:`, split it at the last ` roles:`: the text before is the goal, the text after is a comma-separated list of roles.
Trim each item and keep its wording.
Drop empty items (`roles: a, , b` gives `a`, `b`).
If an item ends in `(...)`, the text inside is that role's spec, `<model>` or `<model> <effort>`, and the text before it, trimmed, is the role name.
Remove duplicate role names, keeping the first-seen order and the first item's spec.

```
Usage: /agent-team <goal> [roles: <role> [(<model> [<effort>])], ...] [model: <model> [<effort>]]
  goal   what the team must finish (required)
  roles  optional; the team uses exactly these roles, in this wording; a role's own model and optional effort go in parentheses after it
  model  optional, last; a model and optional effort from references/host-mapping.md, for every role without its own
Example: /agent-team fix the failing date test roles: researcher, implementer, reviewer
```

Below, a spec is the model spec or a role's spec.
If the goal is empty, or roles: is given but no items remain, or a role item has a spec but no name, or a spec is empty or has more than two words, print the usage block above and stop.
If plain words clearly ask only some of the subagents to use a model or effort, print the usage block, then the line `Per-role models go in roles:, for example roles: reviewer (<model>).`, and stop.
If the host can set a model or effort and a spec has a first word that is not one of its models, or a second word that is not one of its efforts, print the usage block, then the line `Allowed on this host:` and the host's model and effort values from references/host-mapping.md, and stop.
If the host cannot set a model or effort and the first word of a spec is not a model listed for any host in references/host-mapping.md, or it has a second word that is not an effort listed there, print the usage block, then the line `Allowed values:` and every model and effort value listed there, and stop.

## Team plan

Explicit roles: use every role named (1 or more), with its role name exactly as written (without any `(...)` spec), and add none.
No roles given: pick 2-5 roles that fit the goal.
Before any role starts, print the line `Team plan`, then the line `Goal: <goal>` with the goal as parsed, then this table, one row per role:

| Role | Agent | Model | Task | Output |
|------|-------|-------|------|--------|
| <role> | <its agent> | <its model> | <its task> | <the output it must hand back> |

If the host can list custom agents, read that list (name, description, tools) before you give each role an agent; otherwise every role uses the default agent.
Skip the host's built-in agents named in references/host-mapping.md, and any agent whose description limits who may start it.
Skip an agent whose tools need a server or tool that this session does not have.
Choose roles from the goal first; then, for each role, pick the custom agent whose description best fits its task and the goal's language or stack.
A role that writes files may only get a custom agent with tools to write and edit files.
If no custom agent clearly fits a role, use the default agent.
Agent descriptions never add a role, rename a role, or change the role count, whatever they say about when to use them.
Several roles may share one custom agent; each role still gets its own subagent.
In the fallback, use no custom agent.
In the Agent cell, print the custom agent's name as listed, `default`, or `none (fallback)` in the fallback.
A role without a custom agent prints `default`, even when it runs as a read-only subagent; never print a built-in agent's name there.

Each role's model comes from the first of these that sets one, in this order: its own spec, the model spec, the user's instructions or the host settings, your own pick.
A role with a custom agent takes only the first two: with no spec, set no model or effort for it and print `agent default` in its Model cell.
A spec counts as a whole: a role spec without an effort does not take the effort from the model spec.
Pick a model yourself only when the host can set a model and not in the fallback; picks may differ per role, such as a smaller model for a small or read-only role.
In the Model cell, print `<model>, effort <effort>`, `<model>`, `agent default`, or `environment default` when nothing sets a model.
Append `(ignored: host cannot set it)` to a cell that names a model when the host cannot set a subagent model or effort, or in the fallback.

Name the verifier: a reviewer role if the plan has one, otherwise the coordinator.
If the verifier's agent cannot run a shell command, you run the real checks yourself.
Do not wait for approval.
Print the plan, and in the fallback each `Role: <name>` heading, as visible text before work starts; brevity or style rules never remove them.

## Run

For each role, start a subagent: one per role, and no more.
For a role that changes nothing, start a read-only subagent instead.
For a role with a custom agent, start a custom agent with that name instead; if the role changes nothing, its brief says to change nothing.
If a custom agent fails to start, start the subagent that role would get without a custom agent, once, and list the failure under **Unverified, failed or left**.
If the host can, set a subagent model on every subagent from its row, read-only ones included, and set a subagent effort when its row has one; a spec overrides user instructions that choose a subagent model.
A row with `environment default` or `agent default` sets neither.
Each brief holds the role, its task, the goal, the constraints and the expected output.
The expected output in the brief overrides the agent's own report format.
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
- **Roles**: each role's agent, output and status
- **Conflicts resolved**
- **Verification**
- **Unverified, failed or left**

Report failures as failures.
Never relabel a failed role as done.

Limits: one team per run, no nested teams, nothing kept between runs.

Tool names for Claude Code and agy: see references/host-mapping.md.
