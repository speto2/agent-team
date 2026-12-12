#!/usr/bin/env bash
# Start the Agent Team dashboard for local testing and open it in the system browser.
# Usage: bash start-dashboard.sh [--stop] [--no-open] [--session ID] [--port N] [--state-dir DIR]
#   (no flags)    start, or reuse the server already running on the port, then open the browser
#   --stop        stop the running dashboard server
#   --no-open     start without opening the browser
#   --session ID  follow this Claude Code session (default: newest transcript for this directory)
#   --port N      listen on N (default $AGENT_TEAM_DASHBOARD_PORT or 8765)
#   --state-dir D keep saved runs and the log in D (default: XDG state dir)
# The server listens on 127.0.0.1 only. Its log is <state dir>/server.log.
# Exit: 0 started, reused or stopped; 1 the server did not start; 2 usage error.
set -euo pipefail

usage() {
  echo "Usage: bash start-dashboard.sh [--stop] [--no-open] [--session ID] [--port N] [--state-dir DIR]" >&2
  exit 2
}

root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
server="$root/dashboard/server.py"
[ -f "$server" ] || { echo "start-dashboard.sh: $server not found" >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "start-dashboard.sh: python3 not found" >&2; exit 1; }

stop=0
open=1
args=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    --stop) stop=1; shift ;;
    --no-open) open=0; shift ;;
    --session|--port|--state-dir)
      [ "$#" -ge 2 ] || usage
      args+=("$1" "$2")
      shift 2
      ;;
    *) usage ;;
  esac
done

if [ "$stop" -eq 1 ]; then
  exec python3 "$server" --stop ${args[@]+"${args[@]}"}
fi

# The server guesses the newest transcript from the current directory.
cd "$root"

flags=(--launch)
[ "$open" -eq 1 ] && flags+=(--open)

# --launch prints exactly one line: the URL, or "dashboard unavailable: ...".
out="$(python3 "$server" "${flags[@]}" ${args[@]+"${args[@]}"})"
echo "$out"
case "$out" in
  "dashboard unavailable"*) exit 1 ;;
esac
