---
name: agent-team
description: Use when the user types /agent-team to have a goal completed by a small coordinated team of agents.
disable-model-invocation: true
---

# Agent Team

You are the coordinator.

## Input

Goal is the text after `/agent-team`.
If empty, or containing `--dashboard`, `roles:`, `model:`, or plain words requesting a model/effort for any or all subagents (even misspelled, e.g. "use opus for all subagents" or "have the reviewer use opus"), read `references/input-spec.md` (and `references/host-mapping.md`) and follow its parsing and stop rules first; on a stop, print only the required lines and start no subagents.

## Team plan

Explicit roles: use all named (1+), exact wording without `(...)`, add none. Dynamic (no roles): pick 2-5 fitting the goal.
Before starting roles, visibly print `Team plan`, `Goal: <goal>` (as parsed), and:

| Role | Agent | Model | Task | Output |
|------|-------|-------|------|--------|

- **Agents:** If supported, `list custom agents` (name, description, tools); skip built-ins (`references/host-mapping.md`), launch-restricted agents, and agents needing missing tools/servers. Pick roles from the goal first (descriptions never add/rename/recount roles); assign best task/stack fit (writers need write and edit tools), else `default`. Roles may share a custom agent (one subagent each); fallback uses none. Cell: listed name, `default` (never print a built-in name, even read-only), or `none (fallback)`.
- **Models:** Precedence: role spec > model spec > user/host setting > coordinator pick (only when the host can set a model and not in fallback; may vary per role). Custom-agent roles use only the first two (`agent default` if unset). A spec counts as a whole (role spec without effort ignores model spec effort). Cell: `<model>, effort <effort>`, `<model>`, `agent default`, or `environment default`; append `(ignored: host cannot set it)` when naming a model on unsupported hosts or fallback.
- **Verifier:** Reviewer role if planned (starts after every role that changes files finishes), else coordinator; if it cannot `run a shell command`, you run checks. Never wait for approval; style/brevity rules never hide or reformat the plan or fallback `Role: <name>`.

## Baseline

Before starting roles, run existing checks (tests, type checks, linters, builds per README/config/manifest); record pass/fail, failing names, and warning counts. Print `Baseline: <each check and its result>` or `Baseline: none` (if none or no shell). Fix nothing.

## Run

- If `--dashboard` is set, follow `references/dashboard.md` before starting roles.
- Start one plain subagent per role (never host team/teammate features — "No team features" in `references/host-mapping.md`). `name a subagent` after its role if supported, else keep its id to `message a subagent`.
- Non-writers: `start a read-only subagent`. Custom-agent roles: `start a custom agent` by name (read-only brief says change nothing; if it fails to start, retry once as non-custom and list under **Unverified, failed or left**).
- If supported, `set a subagent model` (read-only included) and `set a subagent effort` from the row (specs override user instructions; `agent default`/`environment default` set neither).
- Briefs: role, task, goal, constraints, expected output (overrides the agent's format).
- Parallelize independent roles with disjoint writer files; serialize shared files; pass upstream input to dependent roles. Roles report only to the coordinator.

## Fallback

If the host cannot start subagents, run each role yourself in plan order under `Role: <name>` (plan, verification, report unchanged).

## Integrate and verify

Read all outputs; resolve conflicts with reasons. Verifier checks combined result against the goal and runs real checks. Reviewer brief gets goal, each role's task, and changed files/diff — not the other roles' reports. Rerun all baseline checks and compare results and warning counts.

## Fix loop

Failures: new check failures, higher warnings, or reviewer gaps (baseline failures go under **Verification** only). On failure, follow `references/fix-loop.md` (message causing subagent with exact output; never start a new subagent unless messaging fails; max 3 rounds/role).

## Final report

Print these bold labels in order (never `#` headings; brevity rules never omit them):

- **Result**
- **Roles**: agent, output, status, `rounds: <n>` (`0` if never messaged)
- **Conflicts resolved**
- **Verification**: baseline, final results, pre-existing baseline failures
- **Unverified, failed or left**: open failures with last failing output

Never relabel a failed role as done. Limits: one team per run, no nested teams, nothing kept between runs.

Tool names, models, built-ins, and `agy` rules (`## On agy`, ignored on Claude Code): `references/host-mapping.md`.
