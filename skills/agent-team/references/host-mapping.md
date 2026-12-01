# Host mapping

Tool names for each capability phrase used in SKILL.md.

| Capability | Claude Code | agy |
|---|---|---|
| start a subagent | `Agent`, `subagent_type: general-purpose` | `invoke_subagent`, `TypeName: self` |
| start a read-only subagent | `Agent`, `subagent_type: Explore` | `invoke_subagent`, `TypeName: research` |
| list custom agents | the `Available agent types` list in the system prompt (name, description, tools) | unverified: none known; treat as none |
| start a custom agent | `Agent`, `subagent_type: <listed name>`, plugin prefix kept (such as `ecc:code-reviewer`) | unverified: none known; treat as none |
| set a subagent model | `Agent`, `model` | unverified: none known; treat as cannot set |
| set a subagent effort | `Agent`, `effort` | unverified: none known; treat as cannot set |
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
- agy: unverified; treat as unable to set a model or effort.

## Built-in agents

Not custom agents; skip them when giving roles an agent.

- Claude Code: `general-purpose`, `Explore`, `Plan`, `claude`, `claude-code-guide`, `statusline-setup`.
- agy: unverified; treat every agent type as built-in.

## Parallel starts

- Claude Code: several `Agent` calls in one response run in parallel (`dispatching-parallel-agents/SKILL.md` L68-L77).
- agy: several `invoke_subagent` calls in one turn. **Unverified.**

If neither subagent tool exists, use the fallback in SKILL.md.
