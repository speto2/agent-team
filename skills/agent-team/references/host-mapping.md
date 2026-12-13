# Host mapping

Tool names for each capability phrase used in SKILL.md.

| Capability | Claude Code | agy |
|---|---|---|
| start a subagent | `Agent`, `subagent_type: general-purpose` | `invoke_subagent`, `TypeName: self`, `Role` (2–5 words), `Workspace: inherit` (default) |
| start a read-only subagent | `Agent`, `subagent_type: Explore` | `invoke_subagent`, `TypeName: research`, `Role` (2–5 words) |
| list custom agents | the `Available agent types` list in the system prompt (name, description, tools) | the `Available subagents` list in `<subagents>` (name and description only; no `tools` list) |
| start a custom agent | `Agent`, `subagent_type: <listed name>`, plugin prefix kept (such as `ecc:code-reviewer`) | `invoke_subagent`, `TypeName: <listed name>`, `Role` (2–5 words); use `default` (`self`) for write roles since tools are not listed |
| set a subagent model | `Agent`, `model` | `invoke_subagent`, `Model` |
| set a subagent effort | `Agent`, `effort` | none (`invoke_subagent` has no effort parameter) |
| name a subagent | none: never pass `name` or `team_name` to `Agent` (a named spawn becomes an Agent Teams teammate when `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS` is set); keep the `agentId` the `Agent` result returns and use it as `SendMessage` `to:` | unverified: none known; message the subagent by the id `invoke_subagent` returns |
| message a subagent | `SendMessage` | `send_message` |
| run a shell command | `Bash` | `run_command` |
| read a file | `Read` | `read_file` |
| write a file | `Write` | `write_file` |
| edit a file | `Edit` | `edit_file` |
| ask the user | `AskUserQuestion` | `ask_question` |
| track steps | unverified: check the live tool list; if none, keep the list in the coordinator's messages | `update_steps` |

`write_to_file` is stale; do not use it. Use `write_file`.

## Model and effort values

Values every spec (`model:`, plain words, or a role's `(...)`) accepts, per host (listed here because `|` breaks table cells). A host that cannot set a model or effort accepts any listed model, optionally followed by any listed effort, and ignores them.

- Claude Code model: `haiku`, `sonnet`, `opus`, `fable`.
- Claude Code effort: `low`, `medium`, `high`, `xhigh`, `max`.
- agy model: `inherit`, `flash_lite`, `flash`, `pro`.
- agy effort: none (not supported by `invoke_subagent`).

## Built-in agents

Not custom agents; skip them when giving roles an agent.

- Claude Code: `general-purpose`, `Explore`, `Plan`, `claude`, `claude-code-guide`, `statusline-setup`.
- agy: `self`, `research`, `image-generator`.

## Parallel starts

- Claude Code: several `Agent` calls in one response run in parallel (`dispatching-parallel-agents/SKILL.md` L68-L77).
- agy: several `invoke_subagent` calls in one turn (launches in background and wakes parent on message; live team run unverified).

If neither subagent tool exists, use the fallback in SKILL.md.

## No team features

- Claude Code: never call `TeamCreate` or `TeamDelete`, and never pass `name` or `team_name` to `Agent`, even when `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS` is set. Every role is a plain `Agent` subagent, messaged by its `agentId`.
- agy: use only `invoke_subagent`; see `## On agy` below.

## Dashboard

The `--dashboard` flag works on Claude Code and `agy`. Launch commands and the unsupported-host line (`dashboard unavailable: Claude Code and agy only`) live in `references/dashboard.md`. See `dashboard/README.md`.

- Claude Code: uses `Bash` (the "run a shell command" row), `$CLAUDE_CODE_SESSION_ID`, and transcript files under `~/.claude/projects/`. `references/dashboard.md` runs one `Bash` command that starts `dashboard/server.py`.
- agy: uses `run_command` (with `BypassSandbox: true` since `server.py` binds `127.0.0.1:8765`, writes to `${XDG_STATE_HOME:-~/.local/state}/agent-team-dashboard`, and detaches), `$ANTIGRAVITY_CONVERSATION_ID`, and `<ANTIGRAVITY_APP_DATA_DIR>/brain/<id>/.system_generated/logs/transcript.jsonl` (default `~/.gemini/antigravity-cli/brain`). `references/dashboard.md` runs one `run_command` call that starts `dashboard/server.py --host agy`.

## On agy

Apply this section only when running on agy; ignore it on Claude Code.

- **Subagent dispatch wins over general rules.** Use `start a subagent` and `start a read-only subagent` in the shared workspace rather than external multi-agent orchestration rules, and do not start an exploratory subagent before printing `Team plan` or beyond the planned roles.
- **Model and effort.** `agy` supports setting a subagent model from `## Model and effort values` above but has no subagent effort setting, so any effort word in a spec stops under `Allowed on this host:`. When no model is given and user instructions set none, prefer the host's `inherit` default unless a smaller listed model fits a small or read-only role.
- **Custom agents.** `agy`'s agent list gives names and descriptions without per-agent tool lists; assign a listed custom agent only to a read-only role (or when its description confirms write access), and use `default` for write roles.
- **Formatting.** Style, brevity, or trailing-note rules never omit, merge, or reformat `Team plan`, `Goal:`, the table, `Role: <name>`, or the five **Final report** labels.
