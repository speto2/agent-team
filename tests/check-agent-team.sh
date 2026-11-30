#!/usr/bin/env bash
# Static check of an agent-team skill folder against the PLAN.md Shared contract (K1-K8).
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
)
# K7: required in host-mapping.md
k7=(
  'Claude Code' 'agy' "${k1[@]}"
  '`Agent`' 'subagent_type: general-purpose' 'subagent_type: Explore' 'SendMessage'
  '`Bash`' '`Read`' '`Write`' '`Edit`' 'AskUserQuestion' 'invoke_subagent'
  'TypeName: self' 'TypeName: research' 'send_message' 'run_command' 'read_file'
  'write_file' 'edit_file' 'ask_question' 'update_steps'
  '`model`' '`effort`' '`haiku`, `sonnet`, `opus`, `fable`' '`low`, `medium`, `high`, `xhigh`, `max`'
)
# K3 start, K4 literals, K5 headings in order
c9=(
  'Usage: /agent-team' '| Role | Task | Output |' 'Role: <name>'
  '**Result**' '**Roles**' '**Conflicts resolved**' '**Verification**' '**Unverified, failed or left**'
  '[model: <model> [<effort>]]' 'Model: environment default' 'set a subagent model' 'set a subagent effort' 'Allowed on this host:'
  'If the host can set a model or effort and the model spec names'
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
  if [ -z "$miss" ]; then pass C9; else fail C9 "missing:$miss"; fi
fi

# C10
if [ ! -f "$map" ]; then
  fail C10 "$map not found"
else
  miss=$(missing_in "$map" "${k7[@]}")
  if [ -z "$miss" ]; then pass C10; else fail C10 "missing:$miss"; fi
fi

[ "$fails" -eq 0 ] && exit 0 || exit 1
