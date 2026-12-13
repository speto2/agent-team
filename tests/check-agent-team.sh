#!/usr/bin/env bash
# Static check of an agent-team skill folder against the PLAN.md Shared contract (K1-K8).
# Checks: C1-C5 SKILL.md frontmatter; C7 no host tool names in host-agnostic skill files;
#   C8 reference links and files; C9 required contract text across SKILL.md and references;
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
input_ref="$dir/references/input-spec.md"
dash_ref="$dir/references/dashboard.md"
fix_ref="$dir/references/fix-loop.md"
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
  '## On agy' 'ignore it on Claude Code'
)
# K3-K5 & core contract literals in SKILL.md
c9_skill=(
  '| Role | Agent | Model | Task | Output |' 'Goal: <goal>' 'Role: <name>'
  '**Result**' '**Roles**' '**Conflicts resolved**' '**Verification**' '**Unverified, failed or left**'
  '`<model>, effort <effort>`' '`agent default`' '`environment default`' '`(ignored: host cannot set it)`'
  '`list custom agents`' 'write and edit tools' 'never print a built-in name' 'none (fallback)'
  'A spec counts as a whole' 'only when the host can set a model and not in fallback'
  'starts after every role that changes files finishes' 'not the other roles'"'"' reports'
  '## Baseline' '`Baseline: <each check and its result>`' '`Baseline: none`'
  '## Run' 'No team features' '`start a read-only subagent`' '`start a custom agent`'
  '`set a subagent model`' '`set a subagent effort`' 'fails to start' 'overrides the agent'
  '## Fix loop' 'never start a new subagent unless messaging fails' 'max 3 rounds/role'
  '`rounds: <n>`'
)
# Input parsing and stop rules in references/input-spec.md
c9_input=(
  'Usage: /agent-team <goal> [roles: <role> [(<model> [<effort>])], ...] [model: <model> [<effort>]]'
  'standalone word `--dashboard`'
  'split it at the last ` model:`' 'split it at the last ` roles:`'
  'close to a listed model name' 'give a spec of that effort alone'
  'the plain-words spec, effort included, is dropped'
  'remove that plain-words phrase wherever it appears' 'even when ` model:` gives the spec'
  'match every listed value case-insensitively' 'pass and print each value as written there'
  'If an item ends in `(...)`, the text inside is that role' 'keeping the first-seen order and the first item'
  'a role item has a spec but no name' 'has more than two words'
  'clearly ask only some of the subagents'
  'Per-role models go in roles:, for example roles: reviewer (<model>).'
  'Allowed on this host:' 'Allowed values:'
  'is not a model listed for any host' 'it has a second word that is not an effort listed there'
)
# Dashboard launch rules in references/dashboard.md
c9_dash=(
  '--launch --open --session "$CLAUDE_CODE_SESSION_ID"'
  '--launch --open --host agy --session "$ANTIGRAVITY_CONVERSATION_ID"'
  'dashboard unavailable: Claude Code and agy only'
  'never let it fail or stop the run'
)
# Fix loop procedure in references/fix-loop.md
c9_fix=(
  'already failed in the baseline is not a failure'
  'exact failing output'
  'One round is one message sent back to a role'
  'at most 3 rounds'
  'Never start a new subagent for a fix'
  'redo the role'"'"'s work yourself'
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

  # C7: no forbidden host strings in SKILL.md or host-agnostic reference files
  found=""
  for f in "$skill" "$input_ref" "$fix_ref"; do
    [ -f "$f" ] || continue
    for p in "${k6[@]}"; do
      grep -qF -- "$p" "$f" && found="$found [$(basename "$f"):$p]"
    done
  done
  if [ -z "$found" ]; then pass C7; else fail C7 "forbidden strings found:$found"; fi

  # C8: SKILL.md links all reference files and each file exists
  miss_ref=""
  for r in 'references/host-mapping.md' 'references/input-spec.md' 'references/dashboard.md' 'references/fix-loop.md'; do
    grep -qF -- "$r" "$skill" || miss_ref="$miss_ref [link:$r]"
    [ -f "$dir/$r" ] || miss_ref="$miss_ref [file:$r]"
  done
  if [ -z "$miss_ref" ]; then pass C8; else fail C8 "missing:$miss_ref"; fi

  # C9: required contract text across SKILL.md and references
  miss=$(missing_in "$skill" "${c9_skill[@]}")
  if [ -f "$input_ref" ]; then
    miss="$miss$(missing_in "$input_ref" "${c9_input[@]}")"
    # plain-words removal must come before the roles split
    pw=$(grep -nF -- 'remove that plain-words phrase' "$input_ref" | head -n 1 | cut -d: -f1)
    rs=$(grep -nF -- 'split it at the last ` roles:`' "$input_ref" | head -n 1 | cut -d: -f1)
    if [ -n "$pw" ] && [ -n "$rs" ] && [ "$pw" -ge "$rs" ]; then miss="$miss [plain-words removal after roles split]"; fi
  else
    miss="$miss [missing $input_ref]"
  fi
  if [ -f "$dash_ref" ]; then
    miss="$miss$(missing_in "$dash_ref" "${c9_dash[@]}")"
  else
    miss="$miss [missing $dash_ref]"
  fi
  if [ -f "$fix_ref" ]; then
    miss="$miss$(missing_in "$fix_ref" "${c9_fix[@]}")"
  else
    miss="$miss [missing $fix_ref]"
  fi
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
