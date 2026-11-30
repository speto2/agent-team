# agent-team

A slash-command skill that has a small, coordinated team of agents complete one goal. It works in [Claude Code](https://claude.com/claude-code) and in Antigravity (`agy`).

You type `/agent-team <goal>`. The skill acts as coordinator:

1. Prints a team plan table (`| Role | Task | Output |`).
2. Starts one subagent per role, running independent roles in parallel.
3. Merges the outputs, resolves conflicts and runs a verification step.
4. Prints a final report with five bold labels: **Result**, **Roles**, **Conflicts resolved**, **Verification**, **Unverified, failed or left**.

## Installation

Clone the repository and link the skill folder into your host's skills directory. Run the link commands from the repository root, and keep the quotes: they protect paths that contain spaces.

```bash
git clone https://github.com/speto2/agent-team.git
cd agent-team
```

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
Usage: /agent-team <goal> [roles: <role>, <role>, ...] [model: <model> [<effort>]]
  goal   what the team must finish (required)
  roles  optional; the team uses exactly these roles, in this wording
  model  optional, last; a model and optional effort the host accepts, for every subagent
Example: /agent-team fix the failing date test roles: researcher, implementer, reviewer
```

Examples:

```
/agent-team add input validation to the signup form
/agent-team fix the failing date test roles: researcher, implementer, reviewer
/agent-team fix the failing date test model: haiku high
```

The first command lets the coordinator pick the roles. The second uses exactly the three roles named. The third runs every subagent on `haiku` at `high` effort.

## Configuration

The skill has no config file. Its behavior is set by the command text and the skill files.

| Option | Behavior |
|---|---|
| No `roles:` | The coordinator picks 2–5 roles that fit the goal. |
| `roles: a, b, c` | The team uses every listed role, as written, and adds none. The text is split at the last ` roles:`. Each item is trimmed. Empty items and duplicates are dropped, and first-seen order is kept. |
| No `model:` | Subagents use the environment default: your host settings and your own instructions. |
| `model: <model> [<effort>]` | Every subagent, read-only ones included, uses that model, and that effort if given. `model:` comes last. Allowed values per host are in [`references/host-mapping.md`](skills/agent-team/references/host-mapping.md). Plain words such as "use haiku high for the subagents" also work. The team plan prints a `Model:` line. |
| Empty goal or empty role list | The skill prints the usage block and stops. |
| Unknown model or effort | The skill prints the usage block and the values allowed on this host, then stops. |

Other behavior:

- **Slash-only.** `disable-model-invocation: true` in the frontmatter means the skill runs only when you type `/agent-team`.
- **Verifier.** A reviewer role verifies the result if the plan has one. Otherwise the coordinator verifies it.
- **Fallback.** If the host cannot start subagents, the coordinator does each role itself, in plan order, under a `Role: <name>` heading. The plan and the report stay the same.
- **Limits.** One team per run, no nested teams, no per-role model or effort, and nothing kept between runs.
- **Host tools.** `SKILL.md` uses capability phrases only. [`references/host-mapping.md`](skills/agent-team/references/host-mapping.md) maps each phrase to its Claude Code and `agy` tool name.

## Project structure

```
skills/agent-team/
├── SKILL.md                    # the skill (host-agnostic)
└── references/
    └── host-mapping.md         # capability to tool name, per host
tests/
└── check-agent-team.sh         # static check, rules C1–C10
```

## Status

v1 is not fully verified yet. Both hosts were tested, but `SKILL.md` changed on 2026-11-30 and the `agy` checks have not been re-run since.

Known limitations:

- Parallel subagent starts on `agy` are unverified.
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

All active checks (C1–C5, C7–C10) must pass:

| Check | What it verifies |
|---|---|
| C1 | `SKILL.md` opens with a `---` frontmatter block. |
| C2 | The frontmatter has `name: agent-team`, and the folder is named `agent-team`. |
| C3 | `description:` starts with `Use when` and contains `/agent-team`. |
| C4 | The frontmatter has `disable-model-invocation: true`. |
| C5 | The frontmatter is at most 1024 characters. |
| C6 | `SKILL.md` contains no host tool names or host-specific strings. |
| C7 | `SKILL.md` links `references/host-mapping.md`. |
| C8 | `SKILL.md` contains the usage line, the plan table header, the `Role: <name>` heading and all five report labels. |
| C9 | `host-mapping.md` lists every capability phrase and its Claude Code and `agy` tool names. |
