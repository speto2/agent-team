# Dashboard launch

Read this file only when `--dashboard` is set. Without `--dashboard`, do nothing for the dashboard.

- **Claude Code:** Before the first role starts, run a shell command — exactly one, this one as written — and print the one line it outputs:

```
d="$(realpath "$HOME/.claude/skills/agent-team" 2>/dev/null)/../../dashboard"; if [ -f "$d/server.py" ]; then python3 "$d/server.py" --launch --open --session "$CLAUDE_CODE_SESSION_ID" 2>/dev/null || echo "dashboard unavailable: could not start"; else echo "dashboard unavailable: not found"; fi
```

- **agy:** Before the first role starts, run a shell command — exactly one, this one as written (with `BypassSandbox: true`; see `references/host-mapping.md`) — and print the one line it outputs:

```
d="$(realpath "$HOME/.gemini/config/skills/agent-team" 2>/dev/null)/../../dashboard"; if [ -f "$d/server.py" ]; then python3 "$d/server.py" --launch --open --host agy --session "$ANTIGRAVITY_CONVERSATION_ID" 2>/dev/null || echo "dashboard unavailable: could not start"; else echo "dashboard unavailable: not found"; fi
```

- **Any other host:** On any other host, print `dashboard unavailable: Claude Code and agy only` and go on.

Never wait on, read, or depend on the dashboard, and never let it fail or stop the run.
