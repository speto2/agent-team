#!/usr/bin/env bash
# Static check of an agent-team skill folder against the PLAN.md Shared contract (K1-K8).
# Checks: C1-C5 SKILL.md frontmatter; C7 no host tool names; C8 mapping link; C9 required SKILL.md text;
#   C10 required host-mapping.md text (model/effort value lists are not repeated here, only their bullets);
#   C11 README drift (check IDs run = README table = README tree comment; missing README fails).
# Usage: bash check-agent-team.sh <skill-dir>
# Exit: 0 all checks pass, 1 any check fails, 2 usage error.
set -u

if [ "$#" -lt 1 ]; then
  echo "Usage: bash check-agent-team.sh <skill-dir>"
  exit 2
fi

dir="$1"
skill="$dir/SKILL.md"
map="$dir/references/host-mapping.md"
fails=0

pass() { echo "PASS $1"; }
fail() { echo "FAIL $1: $2"; fails=$((fails + 1)); }

# K6: forbidden in SKILL.md (single-quoted so backticks and $ARGUMENTS stay literal)
k6=(
  '`Agent`' 'Agent tool' 'SendMessage' 'TaskStop' 'AskUserQuestion' 'subagent_type'
  '`Bash`' '`Read`' '`Write`' '`Edit`' '`Skill`' '`Explore`' 'TodoWrite' 'general-purpose'
  'invoke_subagent' 'TypeName' 'send_message' 'run_command' 'read_file' 'write_file'
  'edit_file' 'ask_question' 'update_steps' 'write_to_file' 'manage_task'
  'Orca' 'orca' 'worktree' '/swarm' '$ARGUMENTS' 'argument-hint'
)
# K1: capability phrases
k1=(
  'start a subagent' 'start a read-only subagent' 'message a subagent' 'run a shell command'
  'read a file' 'write a file' 'edit a file' 'ask the user' 'track steps'
  'set a subagent model' 'set a subagent effort'
  'list custom agents' 'start a custom agent' 'name a subagent'
)
# K7: required in host-mapping.md
k7=(
  'Claude Code' 'agy' "${k1[@]}"
  '`Agent`' 'subagent_type: general-purpose' 'subagent_type: Explore' 'SendMessage'
  '`Bash`' '`Read`' '`Write`' '`Edit`' 'AskUserQuestion' 'invoke_subagent'
  'TypeName: self' 'TypeName: research' 'send_message' 'run_command' 'read_file'
  'write_file' 'edit_file' 'ask_question' 'update_steps'
  '`model`' '`effort`'
  'accepts any listed model, optionally followed by any listed effort'
  '`invoke_subagent`, `Model`' 'has no effort parameter'
  'Available agent types' 'subagent_type: <listed name>'
  'Available subagents' 'TypeName: <listed name>' 'Role'
  'never pass `name` or `team_name` to `Agent`' 'never call `TeamCreate`' '## No team features'
  '`general-purpose`, `Explore`, `Plan`, `claude`, `claude-code-guide`, `statusline-setup`'
  '`self`, `research`, `image-generator`'
)
# K3 start, K4 literals, K5 headings in order
c9=(
  'Usage: /agent-team <goal> [roles: <role> [(<model> [<effort>])], ...] [model: <model> [<effort>]]' '| Role | Agent | Model | Task | Output |' 'Role: <name>'
  '**Result**' '**Roles**' '**Conflicts resolved**' '**Verification**' '**Unverified, failed or left**'
  '`<model>, effort <effort>`' '`environment default` when nothing sets a model' 'Append `(ignored: host cannot set it)` to a cell that names a model'
  'set a subagent model on every subagent from its row' 'set a subagent effort when its row has one' 'Allowed on this host:'
  'A row with `environment default` or `agent default` sets neither.' 'in this order: its own spec, the model spec'
  'A spec counts as a whole' 'only when the host can set a model and not in the fallback'
  'If an item ends in `(...)`, the text inside is that role' 'keeping the first-seen order and the first item'
  'a role item has a spec but no name' 'the plain-words spec, effort included, is dropped'
  'split it at the last ` model:`' 'has more than two words'
  'a first word that is not one of its models' 'a model and optional effort from references/host-mapping.md'
  'If the host can set a model or effort and a spec has'
  'Allowed values:' 'Goal: <goal>'
  'Before the roles split, remove that plain-words phrase wherever it appears' 'even when ` model:` gives the spec'
  'Per-role models go in roles:, for example roles: reviewer (<model>).' 'clearly ask only some of the subagents'
  'give a spec of that effort alone' 'close to a listed model name'
  'and the text before is the goal'
  'match every listed value case-insensitively' 'pass and print each value as written there'
  'is not a model listed for any host' 'it has a second word that is not an effort listed there'
  'If the host can list custom agents' 'limits who may start it' 'Choose roles from the goal first'
  'may only get a custom agent with tools to write and edit files'
  'cannot run a shell command, you run the real checks yourself'
  'If no custom agent clearly fits a role, use the default agent.'
  'never print a built-in agent'"'"'s name there'
  'never add a role, rename a role' 'In the fallback, use no custom agent.'
  'takes only the first two' '`agent default`' 'start a custom agent with that name'
  'overrides the agent' 'fails to start' 'each role'"'"'s agent, output, status and `rounds: <n>`'
  '## On agy' 'ignore it on Claude Code'
  '## Baseline' 'Baseline: <each check and its result>' '`Baseline: none`'
  'starts after every role that changes files has finished' 'not the other roles'"'"' reports'
  '## Fix loop' 'already failed in the baseline is not a failure' 'Never start a new subagent for a fix'
  'One round is one message sent back to a role' 'at most 3 rounds'
)

# missing_in FILE PATTERN... : print each pattern not found as a fixed string, space-separated
missing_in() {
  local f="$1" p out=""
  shift
  for p in "$@"; do
    grep -qF -- "$p" "$f" || out="$out [$p]"
  done
  printf '%s' "$out"
}

if [ ! -f "$skill" ]; then
  for id in C1 C2 C3 C4 C5 C7 C8 C9; do fail "$id" "$skill not found"; done
else
  # Frontmatter: lines between line 1 and the next line that is exactly ---
  fm=$(awk 'NR == 1 { next } /^---$/ { exit } { print }' "$skill")

  # C1
  if [ "$(sed -n 1p "$skill")" != "---" ]; then
    fail C1 "line 1 is not ---"
  elif ! tail -n +2 "$skill" | grep -qx -- '---'; then
    fail C1 "no closing --- after line 1"
  else
    pass C1
  fi

  # C2
  base=$(basename "$dir")
  if ! printf '%s\n' "$fm" | grep -qx 'name: agent-team'; then
    fail C2 "frontmatter has no line 'name: agent-team'"
  elif [ "$base" != "agent-team" ]; then
    fail C2 "folder basename is '$base', not 'agent-team'"
  else
    pass C2
  fi

  # C3
  desc=$(printf '%s\n' "$fm" | grep -m1 '^description:')
  if [ "${desc#description: Use when}" = "$desc" ]; then
    fail C3 "description line does not start 'description: Use when'"
  elif [ "${desc#*/agent-team}" = "$desc" ]; then
    fail C3 "description line does not contain '/agent-team'"
  else
    pass C3
  fi

  # C4
  if printf '%s\n' "$fm" | grep -qx 'disable-model-invocation: true'; then
    pass C4
  else
    fail C4 "frontmatter has no line 'disable-model-invocation: true'"
  fi

  # C5 (characters between the first two --- lines, newlines included)
  fmlen=$(printf '%s\n' "$fm" | wc -m)
  if [ "$fmlen" -le 1024 ]; then pass C5; else fail C5 "frontmatter is $fmlen characters (max 1024)"; fi

  # C6 removed (500-word cap lifted 2026-11-30)

  # C7
  found=""
  for p in "${k6[@]}"; do
    grep -qF -- "$p" "$skill" && found="$found [$p]"
  done
  if [ -z "$found" ]; then pass C7; else fail C7 "forbidden strings found:$found"; fi

  # C8
  if grep -qF -- 'references/host-mapping.md' "$skill"; then
    pass C8
  else
    fail C8 "missing 'references/host-mapping.md'"
  fi

  # C9
  miss=$(missing_in "$skill" "${c9[@]}")
  # plain-words removal must come before the roles split
  pw=$(grep -nF -- 'remove that plain-words phrase' "$skill" | head -n 1 | cut -d: -f1)
  rs=$(grep -nF -- 'split it at the last ` roles:`' "$skill" | head -n 1 | cut -d: -f1)
  if [ -n "$pw" ] && [ -n "$rs" ] && [ "$pw" -ge "$rs" ]; then miss="$miss [plain-words removal after roles split]"; fi
  # the baseline runs before any role starts
  bl=$(grep -nx -- '## Baseline' "$skill" | head -n 1 | cut -d: -f1)
  rn=$(grep -nx -- '## Run' "$skill" | head -n 1 | cut -d: -f1)
  if [ -n "$bl" ] && [ -n "$rn" ] && [ "$bl" -ge "$rn" ]; then miss="$miss [## Baseline after ## Run]"; fi
  if [ -z "$miss" ]; then pass C9; else fail C9 "missing:$miss"; fi
fi

# C10
if [ ! -f "$map" ]; then
  fail C10 "$map not found"
else
  miss=$(missing_in "$map" "${k7[@]}")
  # The model and effort value lists live only in host-mapping.md: require each bullet
  # to exist with at least one backticked value, without repeating the values here.
  for b in 'Claude Code model:' 'Claude Code effort:' 'agy model:'; do
    grep -E -- "^- $b.*\`[^\`]+\`" "$map" > /dev/null || miss="$miss [bullet '- $b' with a backticked value]"
  done
  grep -E -- "^- agy effort:.*none" "$map" > /dev/null || miss="$miss [bullet '- agy effort:' stating none]"
  if [ -z "$miss" ]; then pass C10; else fail C10 "missing:$miss"; fi
fi

# C11: README drift. Check IDs the script runs = IDs in the README table = IDs in the tree comment.
# The README is read from <skill-dir>/../../README.md. A missing README fails C11.
readme="$dir/../../README.md"
if [ ! -f "$readme" ]; then
  fail C11 "$readme not found"
else
  self="${BASH_SOURCE[0]}"
  # IDs from this script's own pass/fail calls
  ran=$(grep -oE '(pass|fail) C[0-9]+' "$self" | grep -oE 'C[0-9]+' | sort -u)
  table=$(grep -oE '^\| C[0-9]+ \|' "$readme" | grep -oE 'C[0-9]+' | sort -u)
  # Tree comment: the line naming check-agent-team.sh, text after "rules"
  tree=$(grep -m1 'check-agent-team\.sh' "$readme" | sed -n 's/.*rules //p')
  treeids=""
  if [ -n "$tree" ]; then
    treeids=$(printf '%s\n' "$tree" | tr ',' '\n' | sed 's/ //g' | while IFS= read -r part; do
      a=${part%%[–-]*}; b=${part##*[–-]}
      a=${a#C}; b=${b#C}
      case "$a$b" in *[!0-9]* | "") continue ;; esac
      i=$a
      while [ "$i" -le "$b" ]; do echo "C$i"; i=$((i + 1)); done
    done | sort -u)
  fi
  if [ -z "$ran" ]; then
    fail C11 "found no pass/fail check IDs in $self"
  elif [ "$ran" != "$table" ]; then
    fail C11 "script runs [$(echo $ran)] but README table lists [$(echo $table)]"
  elif [ "$ran" != "$treeids" ]; then
    fail C11 "script runs [$(echo $ran)] but README tree comment gives [$(echo $treeids)]"
  else
    pass C11
  fi
fi

[ "$fails" -eq 0 ] && exit 0 || exit 1
