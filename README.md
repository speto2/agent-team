# agent-team

A slash-command skill that has a small, coordinated team of agents complete one goal. It works in [Claude Code](https://claude.com/claude-code) and in Antigravity (`agy`).

You type `/agent-team <goal>`. The skill acts as coordinator:

1. Prints a team plan table (`| Role | Agent | Model | Task | Output |`).
2. Runs the project's existing checks (tests, type checks, linters) and prints a `Baseline:` line.
3. Starts one subagent per role, running independent roles in parallel. A role gets a fitting custom agent from the session (for example one added by a plugin) when there is one.
4. Merges the outputs, resolves conflicts and runs a verification step against the baseline.
5. Sends each new failure back to the subagent that caused it, with the exact failing output, for up to 3 rounds per role.
6. Prints a final report with five bold labels: **Result**, **Roles** (with `rounds: <n>` per role), **Conflicts resolved**, **Verification**, **Unverified, failed or left**.

## Installation

Clone the repository and run the installer. It links the skill folder into your host's skills directory.

```bash
git clone https://github.com/speto2/agent-team.git
cd agent-team
bash install.sh --host claude
```

Use `--host agy` for Antigravity (`agy`). The link points at the `skills/agent-team` folder of the clone, wherever you run the script from. Add `--dry-run` to see what it would do. Add `--uninstall` to remove the link.

The installer is safe to repeat. If the link is already there, it prints `already installed` and exits `0`. If the target exists and is anything else, it stops with exit `1` and changes nothing. A usage error exits `2`.

To link by hand instead, run these from the repository root and keep the quotes: they protect paths that contain spaces.

**Claude Code**

```bash
test ! -e ~/.claude/skills/agent-team && ln -s "$(pwd)/skills/agent-team" ~/.claude/skills/agent-team
```

**Antigravity (`agy`)**

```bash
ln -s "$(pwd)/skills/agent-team" "$HOME/.gemini/config/skills/agent-team"
```

## Usage

```
Usage: /agent-team <goal> [roles: <role> [(<model> [<effort>])], ...] [model: <model> [<effort>]] [--dashboard]
  goal   what the team must finish (required)
  roles  optional; the team uses exactly these roles, in this wording; a role's own model and optional effort go in parentheses after it
  model  optional, last; a model and optional effort from references/host-mapping.md, for every role without its own
  --dashboard  optional, a standalone word anywhere in the text; Claude Code and agy; starts a local live dashboard and prints its URL
Example: /agent-team fix the failing date test roles: researcher, implementer, reviewer
```

Examples:

```
/agent-team add input validation to the signup form
/agent-team fix the failing date test roles: researcher, implementer, reviewer
/agent-team fix the failing date test model: haiku high
/agent-team fix the failing date test roles: researcher (haiku), implementer (opus high), reviewer
/agent-team fix the failing date test --dashboard
```

The first command lets the coordinator pick the roles. The second uses exactly the three roles named. The third runs every subagent on `haiku` at `high` effort. The fourth runs the researcher on `haiku` and the implementer on `opus` at `high` effort; the reviewer's model comes from your instructions, your host settings or the coordinator, or, if the reviewer gets a custom agent, from that agent (`agent default`).

The fifth command runs as the first one does and also starts the dashboard.

## Dashboard

Add the standalone word `--dashboard` (anywhere in the text) to start an opt-in, local, read-only live view of the run: agents, their states, files touched, errors, tokens and an estimated cost, at `http://127.0.0.1:8765/`. It works on Claude Code and `agy` and is Linux-first (on `agy`, `run_command` runs with `BypassSandbox: true`). Without the flag nothing changes. With it, the run gets one extra shell command and one extra output line (the URL, or `dashboard unavailable: <reason>`); the skill never waits on the dashboard and a failed start never fails the run. On any other host the skill prints `dashboard unavailable: Claude Code and agy only` and goes on. If your goal itself contains the word `--dashboard`, reword it: it is read as the flag. Start, stop, state, privacy and tests are in [`dashboard/README.md`](dashboard/README.md).

## Configuration

The skill has no config file. Its behavior is set by the command text and the skill files.

| Option | Behavior |
|---|---|
| No `roles:` | The coordinator picks 2–5 roles that fit the goal. |
| `roles: a, b, c` | The team uses every listed role, with its name as written, and adds none. The text is split at the last ` roles:`. Each item is trimmed. Empty items and duplicates are dropped, and first-seen order is kept. An item may end in `(<model> [<effort>])` to set that role's model, as in `researcher (haiku)`; a duplicate keeps the first item's model. |
| No `model:` or role model | The skill sets no model for that role. Your own instructions or host settings decide. If they don't, the coordinator may pick a model per role, such as a smaller model for a small role, on hosts that can set one. A role on a custom agent keeps that agent's own model, and its Model cell reads `agent default`. |
| `model: <model> [<effort>]` | Every role without its own model, read-only ones included, uses that model, and that effort if given. A role's own model wins and counts as a whole: `roles: a (haiku) model: opus high` runs `a` on `haiku` with no effort. `model:` comes last. Allowed values per host are in [`references/host-mapping.md`](skills/agent-team/references/host-mapping.md). Plain words such as "use haiku high for the subagents" also work: the phrase is removed from the command text and checked like `model:`, misspellings included. If `model:` is also given, the plain-words model and effort are dropped. The team plan shows each role's model in a Model column. |
| Empty goal, empty role list, a role model with no role name, or an empty model or one of more than two words (`model:` or a role's `(...)`) | The skill prints the usage block and stops. |
| Plain words asking only some roles to use a model or effort ("have the reviewer use opus") | The skill prints the usage block and `Per-role models go in roles:, for example roles: reviewer (<model>).`, then stops. |
| Unknown model or effort | Every model given (`model:`, plain words, or a role's `(...)`) is checked the same way. The first word must be a model, and a second word, if given, an effort. An effort with no model (`model: high`, or "use high effort") breaks this rule. On a host that can set a model, a spec that breaks this for that host's values stops the run: the skill prints the usage block and `Allowed on this host:` with that host's values. On a host that cannot set a model, the same rule is checked against every listed model and effort; a spec that breaks it stops the run, and the skill prints the usage block and `Allowed values:` with every listed value. A valid spec on such a host continues. On a host that cannot set a model, and in the fallback, every Model cell that names a model adds `(ignored: host cannot set it)`. |

The skill splits the command at the last ` model:` and the last ` roles:`. If your goal itself contains ` model:` or ` roles:`, reword it, or the text after the keyword is read as a model spec or role list. The team plan prints a `Goal:` line with the goal as parsed, so a cut goal is visible before work starts; the run does not wait, so interrupt it if the goal is wrong. A role name ending in `(...)` is read as a model, so `tester (unit)` stops; reword it.

Other behavior:

- **Slash-only.** `disable-model-invocation: true` in the frontmatter means the skill runs only when you type `/agent-team`.
- **Custom agents.** On Claude Code, the coordinator reads the session's custom agents (your own, or ones from plugins such as ECC) and gives each role the one whose description fits its task and the goal's stack, for example `ecc:python-reviewer` for a Python review. Roles are chosen from the goal first; an agent's description never adds or renames a role. A role that writes files only gets an agent with write and edit tools. Built-in agents, agents that only a named workflow may start, and agents needing a tool the session lacks are skipped. No clear fit, or a failed start, means the default subagent; a failed start is also reported under **Unverified, failed or left**. The plan's Agent column shows each role's agent or `default`. `agy` supports `model:` values (`inherit`, `flash_lite`, `flash`, `pro`) with no effort setting; its agent list omits per-agent tool lists, so write roles use the default subagent (`self`) while read-only roles can use a fitting listed custom agent.
- **Verifier.** A reviewer role verifies the result if the plan has one. Otherwise the coordinator verifies it. If the verifier's agent has no shell, the coordinator runs the checks. A reviewer role starts after every role that writes files, and its brief holds the goal, the tasks and the changed files or diff, not the other roles' reports.
- **Baseline.** Before any role starts, the coordinator runs the checks the project already has and prints `Baseline: <each check and its result>`, or `Baseline: none`. Afterwards only new failures and higher warning counts count against the team; checks that already failed are reported under **Verification**.
- **Fix loop.** Each new failure, or a reviewer finding, goes back to the same subagent with the exact failing output, by message, not a new subagent. After the fixes, the checks rerun and the reviewer looks again. One round is one message sent back to a role; each role gets at most 3 rounds (fixed). The loop stops when everything is green or no failing role has rounds left. **Roles** shows `rounds: <n>` per role, and failures still open are listed under **Unverified, failed or left** with their last output.
- **Fallback.** If the host cannot start subagents, the coordinator does each role itself, in plan order, under a `Role: <name>` heading. The plan and the report stay the same.
- **Limits.** One team per run, no nested teams, and nothing kept between runs.
- **Host tools.** `SKILL.md` uses capability phrases only. [`references/host-mapping.md`](skills/agent-team/references/host-mapping.md) maps each phrase to its Claude Code and `agy` tool name.

## Project structure

```
install.sh                      # link or unlink the skill for a host
skills/agent-team/
├── SKILL.md                    # core coordinator workflow (host-agnostic)
└── references/
    ├── host-mapping.md         # capability to tool name, models, built-ins, and agy rules
    ├── input-spec.md           # detailed input parsing, Usage block, and stop rules
    ├── dashboard.md            # --dashboard launch commands per host
    └── fix-loop.md             # 3-round fix loop procedure on failures
dashboard/                      # opt-in live dashboard (--dashboard), Claude Code and agy; not linked by install.sh
├── README.md                   # start/stop, state dir, privacy, findings, collector contract
├── server.py                   # local HTTP server (127.0.0.1:8765), launch/stop, idle exit
├── collector.py                # reads transcripts, dedupes by message id, folds events into state
├── store.py                    # saves, lists, replays and deletes past runs
├── pricing.json                # per-model USD prices (estimates)
├── static/index.html           # the page: inline CSS and JS, no network
├── tools/dedupe_check.py       # read-only check of token dedupe against real transcripts
└── tests/                      # unittest: collector, store, server; fixtures/
tests/
├── eval/
│   ├── run-evals.py            # live behaviour evals (claude -p), cached
│   └── cases.tsv               # eval cases: args text only
└── check-agent-team.sh         # static check, rules C1–C5, C7–C11
```

## Status

v1 is not fully verified yet. Both hosts were tested, but `SKILL.md` changed on 2026-11-30, 2026-12-01 and 2026-12-09 (baseline and fix loop) and the `agy` checks have not been re-run since.

Known limitations:

- The fix loop has not yet run a real fix round live: in the `full-fixer-reviewer` eval the fixer passed first time. Sending a failure back, the rerun and the second review are covered only by the `tests/fixtures/run` transcripts that `check-run.py` grades.
- The fix loop on `agy` is unverified: its "name a subagent" row is unknown, and whether `send_message` can resume a finished subagent is untested.
- "A reviewer role starts after the writers" is checked only as `SKILL.md` text (C9); no transcript check enforces the order.

- Parallel subagent starts on `agy` are unverified.
- Custom agents on `agy` lack per-agent tool lists in the prompt, so write roles stay on `default`.
- Agent matching uses the coordinator's judgement of each agent's description; the static check cannot test it.
- The Claude Code tool for step tracking is unverified. Without one, the coordinator keeps the step list in its messages.
- Global style rules that compress output can hide the team plan. If the plan does not print, turn those rules off for `/agent-team` runs.

## Contributing

Issues and pull requests are welcome. When you edit `SKILL.md`:

- Do not put host tool names in it. Add them to `references/host-mapping.md` instead.
- Keep the five report labels and their order.

Run the static check after every change. It is read-only. It exits `0` when all checks pass, `1` when any fails, and `2` on a usage error.

```bash
bash tests/check-agent-team.sh skills/agent-team
```

All active checks (C1–C5, C7–C11) must pass:

| Check | What it verifies |
|---|---|
| C1 | `SKILL.md` opens with a `---` frontmatter block. |
| C2 | The frontmatter has `name: agent-team`, and the folder is named `agent-team`. |
| C3 | `description:` starts with `Use when` and contains `/agent-team`. |
| C4 | The frontmatter has `disable-model-invocation: true`. |
| C5 | The frontmatter is at most 1024 characters. |
| C7 | `SKILL.md` and the host-agnostic reference files (`input-spec.md`, `fix-loop.md`) contain no host tool names or host-specific strings. |
| C8 | `SKILL.md` links `references/host-mapping.md`, `references/input-spec.md`, `references/dashboard.md`, and `references/fix-loop.md`, and each file exists. |
| C9 | `SKILL.md` and its references contain the usage line, the plan table header with its Agent and Model columns, the custom-agent rules, the `Goal:` line, the Model cell rules, the `Role: <name>` heading, all five report labels, the model/input rules (with plain-words removal before the roles split), the `--dashboard` launch commands, the `## Baseline` section (before `## Run`), the reviewer ordering and brief, the `## Fix loop` rules (round definition, 3-round cap, no new subagent for a fix) and `rounds: <n>` in **Roles**. |
| C10 | `host-mapping.md` lists every capability phrase, its Claude Code and `agy` tool names, the built-in agents to skip, the model and effort values, the rows `agy` treats as cannot set, and the `## On agy` rules. The model and effort values are checked only as backticked values on their bullets, so the list lives in one place. |
| C11 | The check IDs the script runs match the IDs in this table and the range in the project tree comment. A missing `README.md` fails. |

## Testing tools

The offline tests spend nothing and need no network:

```bash
python3 tests/parse-spec.py --test                # answer-key parser for the Input rules, incl. --dashboard (tests/spec-cases.tsv)
python3 tests/test_check_run.py                   # unit tests for the eval grader
python3 -m unittest discover dashboard/tests      # dashboard collector, store and server
```

Live behaviour evals run the skill for real with `claude -p` and grade the transcript. Expected results come from `tests/parse-spec.py`, so each case in `tests/eval/cases.tsv` is just an args text.

```bash
python3 tests/eval/run-evals.py --list              # show cases, spend nothing
python3 tests/eval/run-evals.py --dry-run           # print the claude commands, spend nothing
python3 tests/eval/run-evals.py                     # stop cases only (usage errors; a fraction of a cent each)
python3 tests/eval/run-evals.py --full              # also cases that spawn subagents (costs more)
python3 tests/eval/run-evals.py -k per-role         # filter by name substring; --case NAME for an exact name
```

Each case runs in a throwaway temp dir that holds a tiny git repo and a copy of the skill as a project skill. Claude runs with `--setting-sources project --strict-mcp-config`, so your global `CLAUDE.md`, user settings and hooks, and MCP servers stay out. It is not fully hermetic: user plugins (for example inline ones under `~/.claude/mods`) and auto-memory still load. Each run also has a per-case `--max-budget-usd` cap. The coordinator model is `haiku` unless you pass `--model`. Results are cached in `tests/eval/.cache/` (git-ignored), keyed by all files under `skills/agent-team/`, the args, the model and the `claude` version, so an unchanged re-run costs nothing; use `--no-cache` to force a fresh run. Exit `0` when all pass, `1` on any failure, `2` on a runtime or usage error.
