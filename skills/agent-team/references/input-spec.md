# Input parsing and stop rules

Read this file when the text after `/agent-team` is empty, contains `--dashboard`, `roles:`, or `model:`, or asks in plain words for any or all subagents to use a model or effort.

## Parsing order

The goal is the text after `/agent-team`.

1. **Dashboard flag:** Before any split below, if the text has the standalone word `--dashboard` (set apart by spaces or the ends of the text; `--dashboards`, `x--dashboard`, `--dashboard=1`, and `--dashboard,` are not it), remove it and one adjacent space wherever it appears, and set the dashboard flag.
2. **`model:` split:** If the text contains ` model:`, split it at the last ` model:` first: the text after is the model spec (`<model>` or `<model> <effort>`), and the text before is the goal for the steps below.
3. **Plain-words model/effort:** Plain words that clearly ask all the subagents to use a model, and optionally an effort, also give the model spec, even when the model word is misspelled (close to a listed model name); plain words that ask for an effort but no model give a spec of that effort alone. A model name that only appears in the goal does not give a model spec, and ` model:` wins over plain words: the plain-words spec, effort included, is dropped. Before the roles split, remove that plain-words phrase wherever it appears, in the goal or the role list, even when ` model:` gives the spec; then check the spec below as for ` model:`.
4. **Allowed values:** Read the model and effort values from `references/host-mapping.md`; match every listed value case-insensitively, and pass and print each value as written there.
5. **`roles:` split:** If the text contains ` roles:`, split it at the last ` roles:`: the text before is the goal, the text after is a comma-separated list of roles. Trim each item and keep its wording. Drop empty items (`roles: a, , b` gives `a`, `b`). If an item ends in `(...)`, the text inside is that role's spec, `<model>` or `<model> <effort>`, and the text before it, trimmed, is the role name. Remove duplicate role names, keeping the first-seen order and the first item's spec.

## Usage block

```
Usage: /agent-team <goal> [roles: <role> [(<model> [<effort>])], ...] [model: <model> [<effort>]] [--dashboard]
  goal   what the team must finish (required)
  roles  optional; the team uses exactly these roles, in this wording; a role's own model and optional effort go in parentheses after it
  model  optional, last; a model and optional effort from references/host-mapping.md, for every role without its own
  --dashboard  optional, a standalone word anywhere in the text; Claude Code and agy; starts a local live dashboard, opens it in the system browser and prints its URL
Example: /agent-team fix the failing date test roles: researcher, implementer, reviewer
```

## Stop rules

Below, a spec is the model spec or a role's spec. Check in this order and start no subagents when stopping:

- If the goal is empty, or `roles:` is given but no items remain, or a role item has a spec but no name, or a spec is empty or has more than two words, print the usage block above and stop.
- If plain words clearly ask only some of the subagents to use a model or effort, print the usage block, then the line `Per-role models go in roles:, for example roles: reviewer (<model>).`, and stop.
- If the host can set a model or effort and a spec has a first word that is not one of its models, or a second word that is not one of its efforts, print the usage block, then the line `Allowed on this host:` and the host's model and effort values from `references/host-mapping.md`, and stop.
- If the host cannot set a model or effort and the first word of a spec is not a model listed for any host in `references/host-mapping.md`, or it has a second word that is not an effort listed there, print the usage block, then the line `Allowed values:` and every model and effort value listed there, and stop.
