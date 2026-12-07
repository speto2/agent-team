#!/usr/bin/env bash
# Install or remove the agent-team skill as a symlink in a host's skills directory.
# Usage: bash install.sh --host claude|agy [--uninstall] [--dry-run]
# Exit: 0 ok (including "already installed"), 1 refused or failed, 2 usage error.
set -euo pipefail

usage() {
  echo "Usage: bash install.sh --host claude|agy [--uninstall] [--dry-run]" >&2
  exit 2
}

host=""
uninstall=0
dry=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --host)
      [ "$#" -ge 2 ] || usage
      host="$2"
      shift 2
      ;;
    --uninstall) uninstall=1; shift ;;
    --dry-run) dry=1; shift ;;
    *) usage ;;
  esac
done

case "$host" in
  claude) target="$HOME/.claude/skills/agent-team" ;;
  agy) target="$HOME/.gemini/config/skills/agent-team" ;;
  *) usage ;;
esac

root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
src="$root/skills/agent-team"
if [ ! -f "$src/SKILL.md" ]; then
  echo "Error: $src/SKILL.md not found" >&2
  exit 1
fi

# True when the target is a symlink that points at the source.
points_here() {
  [ -L "$target" ] && [ "$(readlink -- "$target")" = "$src" ]
}

if [ "$uninstall" -eq 1 ]; then
  if points_here; then
    if [ "$dry" -eq 1 ]; then
      echo "Dry run: would remove $target"
    else
      rm -- "$target"
      echo "Removed $target"
    fi
    exit 0
  fi
  if [ -e "$target" ] || [ -L "$target" ]; then
    echo "Refusing: $target is not a symlink to $src. Remove it yourself if you want." >&2
    exit 1
  fi
  echo "Nothing to remove: $target does not exist."
  exit 0
fi

if points_here; then
  echo "already installed: $target -> $src"
  exit 0
fi
if [ -e "$target" ] || [ -L "$target" ]; then
  echo "Refusing: $target already exists and is not a symlink to $src. Move or remove it first." >&2
  exit 1
fi

if [ "$dry" -eq 1 ]; then
  echo "Dry run: would create $(dirname "$target") if missing and link $target -> $src"
  exit 0
fi
mkdir -p -- "$(dirname "$target")"
ln -s -- "$src" "$target"
echo "Installed: $target -> $src"
