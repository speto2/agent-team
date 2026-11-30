# Host mapping

Tool names for each capability phrase used in SKILL.md.

| Capability | Claude Code | agy |
|---|---|---|
| start a subagent | `Agent`, `subagent_type: general-purpose` | `invoke_subagent`, `TypeName: self` |
| start a read-only subagent | `Agent`, `subagent_type: Explore` | `invoke_subagent`, `TypeName: research` |
| message a subagent | `SendMessage` | `send_message` |
| run a shell command | `Bash` | `run_command` |
| read a file | `Read` | `read_file` |
| write a file | `Write` | `write_file` |
| edit a file | `Edit` | `edit_file` |
| ask the user | `AskUserQuestion` | `ask_question` |
| track steps | unverified: check the live tool list; if none, keep the list in the coordinator's messages | `update_steps` |

`write_to_file` is stale; do not use it. Use `write_file`.

## Parallel starts

- Claude Code: several `Agent` calls in one response run in parallel (`dispatching-parallel-agents/SKILL.md` L68-L77).
- agy: several `invoke_subagent` calls in one turn. **Unverified.**

If neither subagent tool exists, use the fallback in SKILL.md.
